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
import re
import sys
import threading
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
_SENSITIVE_KEY = re.compile(
    r"(?i)^(?:[a-z0-9_-]{1,64}[-_])?"
    r"(?:authorization|proxy-authorization|api[-_]?key|secret|token|password|credential|signature|cookie|set-cookie)$"
)


def _redact_value(value: Any) -> Any:
    """Recursively redact credentials in structured event payloads."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            safe_key = redact(key) if isinstance(key, str) else key
            if isinstance(key, str) and isinstance(item, str) and _SENSITIVE_KEY.match(key):
                redacted[safe_key] = "<redacted>"
            else:
                redacted[safe_key] = _redact_value(item)
        return redacted
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_value(item) for item in value]
    return value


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
        self._state_lock = threading.Lock()

    # -- public -----------------------------------------------------------
    def write(self, event: Mapping[str, Any], *, allow_stderr: bool = True) -> bool:
        """Append one event; return ``False`` instead of raising on I/O failure."""
        safe_event = _redact_value(dict(event))
        payload = (
            json.dumps(safe_event, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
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
                with self._state_lock:
                    self.active = candidate
                return True
        reason = "no-candidate"
        if last_error is not None:
            reason = (
                f"{type(last_error).__name__}:errno={last_error.errno}"
                f":winerror={getattr(last_error, 'winerror', None)}"
            )
        if allow_stderr:
            self._diagnose(f"diagnostic event log unavailable ({reason})")
        return False

    # -- internals --------------------------------------------------------
    def _candidates(self) -> tuple[Path, ...]:
        with self._state_lock:
            active = self.active
        if self.fallback is None or self.fallback == active:
            return (active,)
        if active == self.target:
            return (self.target, self.fallback)
        return (self.fallback, self.target)

    def _diagnose(self, message: str) -> None:
        # A permanent fault is reported once; a broken sink must not spam.
        with self._state_lock:
            if self._reported:
                return
            self._reported = True
        self._warn(message)

    def _pending_rotation(self, target: Path) -> Path | None:
        prefix = target.name + ".rotating."
        try:
            entries = target.parent.iterdir()
        except FileNotFoundError:
            return None
        return next(
            (
                path
                for path in entries
                if path.name.startswith(prefix) and path.name[len(prefix):].isdecimal()
            ),
            None,
        )

    def _append(self, target: Path, payload: bytes) -> None:
        target = native_path(target)
        with exclusive_file(target):
            try:
                size = target.stat().st_size
            except FileNotFoundError:
                # A peer finished rotating between the existence check and the
                # stat; the append below recreates the active file.
                size = 0
            if self.max_bytes > 0 and self.backup_count > 0:
                pending = self._pending_rotation(target)
                if pending is not None or (size and size + len(payload) > self.max_bytes):
                    try:
                        if pending is not None:
                            self._rotate(target, pending)
                        if size and size + len(payload) > self.max_bytes:
                            self._rotate(target, None)
                    except OSError as exc:
                        if not is_transient_lock_error(exc):
                            raise
                        # A reader (or a peer mid-rotation) holds the active file.
                        # Keep this record in the active file; the next write retries.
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

    def _rotate(self, target: Path, pending: Path | None = None) -> None:
        # Stage the active file first so a Windows reader holding it cannot
        # evict or corrupt historical .1..N archives before rollover can start.
        stem = target.name + ".rotating"
        if pending is None:
            pending = target.with_name(f"{stem}.{self.backup_count}")
            try:
                os.replace(target, pending)
            except FileNotFoundError:
                # A peer rotated the active file between our size check and this
                # move.  Nothing is lost: the append recreates the active file.
                return
        index = int(pending.suffix[1:])
        while index > 1:
            source = target.with_name(f"{target.name}.{index - 1}")
            if source.exists():
                os.replace(source, target.with_name(f"{target.name}.{index}"))
            # Persist which shift is next so a held archive or killed writer
            # cannot repeat earlier shifts and evict more retained files.
            next_pending = target.with_name(f"{stem}.{index - 1}")
            os.replace(pending, next_pending)
            pending = next_pending
            index -= 1
        os.replace(pending, target.with_name(f"{target.name}.1"))


_sinks_lock = threading.Lock()
_sinks: dict[tuple[Path, Path | None], DurableJsonlLog] = {}


def configured_log_dirs() -> tuple[Path | None, Path | None]:
    """Read the operator-configured primary and fallback diagnostic dirs."""
    primary = os.environ.get(ENV_LOG_DIR, "").strip()
    fallback = os.environ.get(ENV_FALLBACK_DIR, "").strip()
    return (
        Path(primary) if primary else None,
        Path(fallback) if fallback else None,
    )


def diagnostic_log() -> DurableJsonlLog | None:
    """Return the process-scoped durable event sink for the configured dirs."""
    primary, fallback = configured_log_dirs()
    if primary is None:
        return None
    key = (
        Path(os.path.abspath(primary)),
        Path(os.path.abspath(fallback)) if fallback is not None else None,
    )
    with _sinks_lock:
        sink = _sinks.get(key)
        if sink is None:
            sink = DurableJsonlLog(
                key[0] / EVENT_FILE,
                fallback=key[1] / EVENT_FILE if key[1] is not None else None,
            )
            _sinks[key] = sink
        return sink


def emit(event: Mapping[str, Any], *, allow_stderr: bool = True) -> bool:
    """Write one operational event; a missing channel is simply ``False``."""
    sink = diagnostic_log()
    if sink is None:
        return False
    return sink.write(event, allow_stderr=allow_stderr)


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
