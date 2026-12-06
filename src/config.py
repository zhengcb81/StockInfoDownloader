"""Compatibility import for the owned cli.config interface."""

from .stockinfo_dl.cli.config import (
    ConfigError,
    default_config,
    load_companies,
    load_config,
    log,
)
__all__ = [
    "ConfigError",
    "default_config",
    "load_companies",
    "load_config",
    "log",
]

