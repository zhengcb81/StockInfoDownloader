"""Shared pre-command bootstrap for every production SID entry point.

Every ``[project.scripts]`` target and every ``__main__`` block routes through
:func:`bootstrap` before it parses arguments or imports a provider runtime.  It
only prepares process-wide stdio, so it is safe to call more than once and safe
for embedded callers whose streams cannot be reconfigured.
"""

from __future__ import annotations

import sys
from typing import Any

from .logger import log


def _reconfigure(stream: Any, *, errors: str) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(encoding="utf-8", errors=errors)
    except (OSError, ValueError):
        log.debug("entrypoint stdio reconfigure unavailable stream=%r", type(stream).__name__, exc_info=True)


def bootstrap() -> None:
    """Bind UTF-8 machine protocols to stdout and lossy human text to stderr."""
    _reconfigure(sys.stdout, errors="strict")
    _reconfigure(sys.stderr, errors="replace")


__all__ = ["bootstrap"]
