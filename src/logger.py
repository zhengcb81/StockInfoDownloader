"""Compatibility import for the owned observability.logger interface."""

from .stockinfo_dl.observability.logger import (
    DiagnosticArgumentParser,
    configure_diagnostic_log,
    copy,
    diagnostic_file_failed,
    diagnostic_notice,
    entry_logging,
    exclusive_file,
    legacy_cleanup_console,
    log,
    machine_logging,
    native_path,
    redact,
    setup_config_logging,
    setup_logger,
)
__all__ = [
    "DiagnosticArgumentParser",
    "configure_diagnostic_log",
    "copy",
    "diagnostic_file_failed",
    "diagnostic_notice",
    "entry_logging",
    "exclusive_file",
    "legacy_cleanup_console",
    "log",
    "machine_logging",
    "native_path",
    "redact",
    "setup_config_logging",
    "setup_logger",
]

