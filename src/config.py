"""Compatibility import for the owned cli.config interface."""

from .stockinfo_dl.cli.config import (
    ConfigError,
    SidSettings,
    default_config,
    load_companies,
    load_config,
    load_settings,
    log,
)
__all__ = [
    "ConfigError",
    "SidSettings",
    "default_config",
    "load_companies",
    "load_config",
    "load_settings",
    "log",
]

