"""Compatibility import for the owned adapters.storage interface."""

from .stockinfo_dl.adapters.storage import (
    JsonStorage,
    MappingError,
    cast,
    log,
)
