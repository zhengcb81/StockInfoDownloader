"""Own the downloader log sinks, rotation and local credential filtering."""

import argparse
from contextlib import contextmanager
from copy import copy
import logging
import os
from pathlib import Path, PureWindowsPath
import sys
import threading
from typing import Any, Mapping, NoReturn

from ..domain.atomic_io import exclusive_file, native_path
from .durable_log import configured_log_dirs, emit as emit_durable_event
from .redaction import redact

_DEFAULT_MAX_BYTES = 10 * 1024 * 1024
_DEFAULT_BACKUP_COUNT = 5
# The configured logger is the real package root; the legacy name stays as a
# forwarding alias so existing consumers keep capturing the same records.
_ROOT_LOGGER = "stockinfo_dl"
_LEGACY_LOGGER = "stock_downloader"


class _SafeFormatter(logging.Formatter):
    def __init__(self, fmt: str | None = None, datefmt: str | None = None, *, identity: str = ""):
        super().__init__(fmt, datefmt)
        self.identity = redact(identity)

    def format(self, record: logging.LogRecord) -> str:
        owned = copy(record)
        # Another handler may already have cached an unredacted traceback.
        owned.exc_text = None
        message = redact(super().format(owned))
        return f"{self.identity} {message}" if self.identity else message

    def formatException(self, exc_info: Any) -> str:
        current = exc_info[1]
        lines = []
        seen = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            name = type(current).__name__
            lines.append(name)
            frame = current.__traceback__
            while frame is not None:
                code = frame.tb_frame.f_code
                lines.append(f"  {PureWindowsPath(code.co_filename).name}:{frame.tb_lineno} {code.co_name}")
                frame = frame.tb_next
            cause = current.__cause__
            current = cause if cause is not None or current.__suppress_context__ else current.__context__
        return "\n".join(lines)


class _HumanFormatter(_SafeFormatter):
    def formatException(self, exc_info: Any) -> str:
        # The human channel carries the concise message; the file has the stack.
        return ""


class _ConsoleHandler(logging.StreamHandler):
    pass


class _QuietHandler(logging.NullHandler):
    pass


class _FileHandler(logging.FileHandler):
    """Serialize whole records, using short-lived file handles between writes."""

    warn_on_error = False
    reported_error = False

    def __init__(self, target: Path, max_bytes: int, backup_count: int):
        super().__init__(target, mode="a", encoding="utf-8", delay=True)
        self.target = target
        self._pending_marker = target.with_name(target.name + ".rotating.pending")
        self.maxBytes = max_bytes
        self.backupCount = backup_count
        # Validate an unusable configured sink before replacing the active one,
        # and detect any pre-existing interrupted rollover once on startup.
        with exclusive_file(target):
            with target.open("ab"):
                pass
            if max_bytes > 0 and backup_count > 0 and self._find_pending_rotation() is not None:
                try:
                    with self._pending_marker.open("wb"):
                        pass
                except PermissionError as exc:
                    if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33):
                        raise

    def _find_pending_rotation(self) -> Path | None:
        prefix = self.target.name + ".rotating."
        return next(
            (path for path in self.target.parent.iterdir()
             if path.name.startswith(prefix) and path.name[len(prefix):].isdecimal()),
            None,
        )

    def _safe_unlink_marker(self) -> None:
        try:
            self._pending_marker.unlink(missing_ok=True)
        except PermissionError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise

    def _archive(self, pending: Path | None) -> None:
        # Move the active file first. A reader holding it cannot cause an
        # archive to be evicted before we know rollover can start.
        stem = self.target.name + ".rotating"
        if pending is None:
            pending = self.target.with_name(f"{stem}.{self.backupCount}")
            with self._pending_marker.open("wb"):
                pass
            try:
                os.replace(self.target, pending)
            except OSError:
                self._safe_unlink_marker()
                raise
        index = int(pending.suffix[1:])
        while index > 1:
            old = self.target.with_name(f"{self.target.name}.{index - 1}")
            if old.exists():
                os.replace(old, self.target.with_name(f"{self.target.name}.{index}"))
            # Persist which shift is next so a held archive or killed writer
            # cannot repeat earlier shifts and evict more retained files.
            next_pending = self.target.with_name(f"{stem}.{index - 1}")
            os.replace(pending, next_pending)
            pending = next_pending
            index -= 1
        os.replace(pending, self.target.with_name(f"{self.target.name}.1"))
        self._safe_unlink_marker()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            data = (self.format(record) + "\n").encode("utf-8", "backslashreplace")
            with exclusive_file(self.target):
                try:
                    size = self.target.stat().st_size
                except FileNotFoundError:
                    size = 0
                if self.maxBytes > 0 and self.backupCount > 0:
                    self._rotate_if_needed(size, len(data))
                with self.target.open("ab") as stream:
                    stream.write(data)
        except (OSError, ValueError, TypeError):
            self.handleError(record)

    def _rotate_if_needed(self, size: int, record_bytes: int) -> None:
        needs_rollover = bool(size and size + record_bytes > self.maxBytes)
        if not needs_rollover and not self._pending_marker.exists():
            return
        pending = self._find_pending_rotation()
        try:
            if pending is None and not needs_rollover:
                self._pending_marker.unlink(missing_ok=True)
                return
            self._archive(pending)
        except PermissionError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            # A Windows reader can hold the active file, archive, or marker
            # without delete sharing. Preserve the current record.

    def handleError(self, record: logging.LogRecord) -> None:
        first_failure = not self.reported_error
        self.reported_error = True
        if self.warn_on_error and first_failure and sys.stderr is not None:
            error_type = type(sys.exc_info()[1]).__name__
            try:
                print(f"warning: SID log write unavailable ({error_type})", file=sys.stderr)
            except (OSError, ValueError):
                # stderr is unwritable too: stop retrying the warning channel so a
                # broken sink cannot turn into a warning storm on every record.
                self.warn_on_error = False


def diagnostic_file_failed() -> bool:
    """Report an actual failure from the currently attached local file sink."""
    return any(isinstance(handler, _FileHandler) and handler.reported_error for handler in log.handlers)


def _remove_handler(logger: logging.Logger, handler: logging.Handler) -> None:
    logger.removeHandler(handler)
    handler.close()


def _legacy_alias(primary: logging.Logger) -> logging.Logger:
    """Return the legacy logger name as a handler-sharing alias of the package root.

    Existing consumers still call ``logging.getLogger("stock_downloader")``. It
    keeps no sinks of its own: the handler list object is shared with the real
    package-root logger, so every reconcile (including the machine-mode swap)
    applies once and records are never emitted twice.
    """
    alias = logging.getLogger(_LEGACY_LOGGER)
    if alias is not primary:
        if alias.handlers is not primary.handlers:
            alias.handlers = primary.handlers
        alias.setLevel(primary.level)
        alias.propagate = primary.propagate
    return alias


def _ancestor_has_stderr_handler(logger: logging.Logger) -> bool:
    """Return True if an ancestor logger already writes directly to sys.stderr."""
    if sys.stderr is None:
        return False
    parent = logger.parent
    while isinstance(parent, logging.Logger):
        for handler in parent.handlers:
            if (
                isinstance(handler, logging.StreamHandler)
                and not isinstance(handler, logging.FileHandler)
                and getattr(handler, "stream", None) is sys.stderr
            ):
                return True
        if not parent.propagate:
            break
        parent = parent.parent
    return False


def setup_logger(
    name: str = _ROOT_LOGGER,
    level: str = "INFO",
    log_file: str = "",
    console: bool = True,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    backup_count: int = _DEFAULT_BACKUP_COUNT,
    identity: str = "",
) -> logging.Logger:
    """Reconcile the sinks we own with the current configuration."""
    logger = logging.getLogger(name)
    numeric_level = getattr(logging, str(level).upper(), logging.INFO)
    logger.setLevel(numeric_level if isinstance(numeric_level, int) else logging.INFO)
    # Guard against duplicating console output into an ancestor stderr handler
    # while keeping propagation intact for non-stderr collectors (e.g. caplog).
    logger.propagate = console and not _ancestor_has_stderr_handler(logger)
    log_format = "[%(asctime)s] %(levelname)s %(name)s: %(message)s"
    timestamp_format = "%Y-%m-%d %H:%M:%S"
    target = native_path(Path(log_file).absolute()) if log_file else None
    console_handler = None
    file_handler = next(
        (handler for handler in logger.handlers
         if isinstance(handler, _FileHandler) and target == handler.target
         and handler.maxBytes == max_bytes and handler.backupCount == backup_count),
        None,
    )
    if target is not None and file_handler is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = _FileHandler(target, max_bytes, backup_count)
    quiet_handler = None
    for handler in list(logger.handlers):
        if isinstance(handler, _ConsoleHandler):
            if console and handler.stream is sys.stderr:
                console_handler = handler
            else:
                _remove_handler(logger, handler)
        elif isinstance(handler, _FileHandler) and handler is not file_handler:
            _remove_handler(logger, handler)
        elif isinstance(handler, _QuietHandler):
            if console:
                _remove_handler(logger, handler)
            else:
                quiet_handler = handler

    if console and console_handler is None and sys.stderr is not None:
        console_handler = _ConsoleHandler(sys.stderr)
        console_handler.setFormatter(_HumanFormatter(log_format, datefmt=timestamp_format))
        logger.addHandler(console_handler)
    if not console and quiet_handler is None:
        logger.addHandler(_QuietHandler())
    if file_handler is not None:
        file_handler.setFormatter(_SafeFormatter(log_format, datefmt=timestamp_format, identity=identity))
        if file_handler not in logger.handlers:
            logger.addHandler(file_handler)
        file_handler.warn_on_error = console
    if name == _ROOT_LOGGER:
        _legacy_alias(logger)
    return logger


def setup_config_logging(
    config: Mapping[str, Any], *, console: bool = True, identity: str = "", fallback: Path | None = None,
) -> logging.Logger:
    settings = config.get("logging")
    settings = settings if isinstance(settings, dict) else {}
    target = settings.get("log_file") if settings.get("log_to_file", True) else None
    return setup_logger(
        level=str(settings.get("level", "INFO")),
        log_file=str(target or fallback or ""),
        console=console,
        identity=identity,
    )


log = logging.getLogger(_ROOT_LOGGER)
# The legacy consumer name shares this handler list, so one swap covers both.
_legacy_alias(log)


@contextmanager
def legacy_cleanup_console():
    """Keep a legacy downloader's cleanup diagnostics before its wire result."""
    if sys.stderr is None or any(
        isinstance(handler, logging.StreamHandler)
        and not isinstance(handler, logging.FileHandler)
        and handler.stream is sys.stderr
        for handler in log.handlers
    ):
        yield
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_SafeFormatter("%(message)s"))
    log.addHandler(handler)
    try:
        yield
    finally:
        _remove_handler(log, handler)


_machine_state = threading.local()


def _in_machine_mode() -> bool:
    return bool(getattr(_machine_state, "depth", 0) > 0)


@contextmanager
def machine_logging():
    """Use local sinks only during one JSON CLI invocation."""
    alias = _legacy_alias(log)
    previous_handlers = list(log.handlers)
    level, propagate = log.level, log.propagate
    alias_propagate = alias.propagate
    # Mutate the shared handler list in place: rebinding it would detach the
    # legacy alias and silently send machine output through stale sinks.
    log.handlers[:] = [logging.NullHandler()]
    _machine_state.depth = getattr(_machine_state, "depth", 0) + 1
    try:
        log.propagate = False
        alias.propagate = False
        # Embedded callers can intentionally attach a diagnostic console. Keep
        # that route on stderr without touching their original stream or copying
        # the downloader's automatic console handler into the machine command.
        # Only a handler actually streaming to the process stdio is re-routed:
        # an inspecting collector (its own StringIO buffer) must not turn into a
        # second stderr sink for every machine-mode record.
        if sys.stderr is not None:
            for handler in previous_handlers:
                stream = getattr(handler, "stream", None)
                if (
                    isinstance(handler, logging.StreamHandler)
                    and not isinstance(handler, (logging.FileHandler, _ConsoleHandler))
                    and (stream is sys.stdout or stream is sys.stderr)
                ):
                    console = logging.StreamHandler(sys.stderr)
                    console.setLevel(handler.level)
                    console.setFormatter(_SafeFormatter("%(message)s"))
                    log.addHandler(console)
        yield
    finally:
        _machine_state.depth = max(0, getattr(_machine_state, "depth", 1) - 1)
        for handler in list(log.handlers):
            _remove_handler(log, handler)
        log.handlers[:] = previous_handlers
        log.setLevel(level)
        log.propagate = propagate
        alias.propagate = alias_propagate


class DiagnosticArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse.error never returns; it exits after printing usage.
        super().error(redact(message))


def configure_diagnostic_log(target: Path, *, console: bool, identity: str) -> bool:
    """Attach an owned sink while preserving the running operation on I/O failure."""
    try:
        setup_logger(log_file=str(target), console=console, identity=identity)
    except (OSError, RuntimeError, ValueError):
        log.warning("diagnostic log setup unavailable", exc_info=True)
        return False
    return True


class EntryOutcome:
    """Mutable exit record passed into ``entry_logging`` by return-code CLIs."""

    def __init__(self) -> None:
        self.exit_code: int = 0
        self.stage: str = "execution"
        self.outcome: str | None = None

    def record(
        self, exit_code: int, *, stage: str = "execution", outcome: str | None = None,
    ) -> int:
        self.exit_code = exit_code
        self.stage = stage
        self.outcome = outcome
        return exit_code


def _emit_entry_event(stage: str, *, allow_stderr: bool = True, **fields: Any) -> bool:
    """Record one structured event when a durable channel is configured.

    With no configured channel the durable writer is a no-op, so an entry that
    does not opt in keeps its current behaviour byte for byte.
    """
    written = emit_durable_event(
        {"event": "entry", "stage": stage, **fields},
        allow_stderr=allow_stderr,
    )
    if not written and configured_log_dirs()[0] is not None:
        log.warning(
            "durable_event_unavailable stage=%s entry=%s",
            stage,
            fields.get("entry", "unknown"),
        )
    return written


@contextmanager
def entry_logging(
    entry: str, identity: tuple[str, str], version: str, root: Path, *,
    console: bool, notice_on_parser_failure: bool = True,
    outcome: EntryOutcome | None = None,
):
    run_id, attempt_id = identity
    label = f"entry={entry} run_id={run_id} attempt_id={attempt_id} code_version={version}"
    setup_logger(console=console)
    available = configure_diagnostic_log(root / "logs" / f"{entry}.log", console=console, identity=label)
    log.info("entry_started stage=arguments")
    # Emit any start/unavailable warning BEFORE yielding so machine-mode CLIs
    # never emit warning chatter after their terminal JSON line on stderr.
    _emit_entry_event("arguments", entry=entry, outcome="started", code_version=version, allow_stderr=True)
    post_yield_stderr = console and not _in_machine_mode()
    try:
        yield available, label
    except SystemExit as exc:
        if exc.code == 2:
            log.warning("entry_refused stage=arguments exit_code=2", exc_info=True)
            _emit_entry_event(
                "arguments", entry=entry, outcome="refused", exit_code=2,
                code_version=version, allow_stderr=post_yield_stderr,
            )
            if notice_on_parser_failure and (not available or diagnostic_file_failed()):
                diagnostic_notice(identity)
        elif exc.code in (0, None):
            log.info("entry_finished stage=arguments exit_code=0")
            _emit_entry_event(
                "arguments", entry=entry, outcome="finished", exit_code=0,
                code_version=version, allow_stderr=post_yield_stderr,
            )
        else:
            code = exc.code if isinstance(exc.code, int) else 1
            _emit_entry_event(
                "execution", entry=entry, outcome="failed", exit_code=code,
                code_version=version, allow_stderr=post_yield_stderr,
            )
        raise
    except BaseException as exc:
        _emit_entry_event(
            "execution", entry=entry, outcome="failed", error_type=type(exc).__name__,
            code_version=version, allow_stderr=post_yield_stderr,
        )
        raise
    else:
        exit_code = outcome.exit_code if outcome is not None else 0
        stage = outcome.stage if outcome is not None else "execution"
        resolved = (
            (outcome.outcome if outcome is not None else None)
            or ("finished" if exit_code == 0 else "refused" if exit_code == 2 else "failed")
        )
        _emit_entry_event(
            stage, entry=entry, outcome=resolved, exit_code=exit_code,
            code_version=version, allow_stderr=post_yield_stderr,
        )


def diagnostic_notice(identity: tuple[str, str]) -> None:
    """Use stderr only, before any terminal machine response."""
    if sys.stderr is not None:
        try:
            message = f"SID diagnostics unavailable run_id={identity[0]} attempt_id={identity[1]}\n"
            sys.stderr.write(redact(message))
        except (OSError, ValueError):
            return
