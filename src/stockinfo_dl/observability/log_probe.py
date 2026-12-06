"""Self-check command for the durable diagnostic event channel.

Operators can prove that the configured diagnostic sink is writable from the
deployed layout, and CI binds the same command to prove that two unavailable
directories degrade the channel without changing the command's result.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Sequence

from .durable_log import ENV_FALLBACK_DIR, ENV_LOG_DIR, EVENT_FILE, DurableJsonlLog
from .entrypoint import bootstrap
from .redaction import redact

PROBE_EVENT = "diagnostic-channel-probe"
_EXIT_CODES = {"ok": 0, "refused": 3}


def _warn(message: str) -> None:
    """Report degradation on the human channel, never on the machine one."""
    if sys.stderr is None:
        return
    try:
        sys.stderr.write(redact(f"warning: {message}\n"))
        sys.stderr.flush()
    except (OSError, ValueError):
        return


def _configured(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    return Path(raw) if raw else None


def _probe(mode: str, outcome: str) -> bool:
    primary = _configured(ENV_LOG_DIR)
    if primary is None:
        # No configured channel is a deployment fact, not a command failure.
        _warn("no diagnostic event channel is configured")
        return False
    fallback = _configured(ENV_FALLBACK_DIR)
    sink = DurableJsonlLog(
        primary / EVENT_FILE,
        fallback=fallback / EVENT_FILE if fallback is not None else None,
        warn=_warn,
    )
    return sink.write({"event": PROBE_EVENT, "mode": mode, "outcome": outcome})


def main(argv: Sequence[str] | None = None) -> int:
    bootstrap()
    requested = (list(argv) if argv is not None else sys.argv[1:]) or ["ok"]
    mode = requested[0] if requested[0] in _EXIT_CODES else "ok"
    logged = _probe(mode, "ok" if mode == "ok" else "failed")
    print(  # protocol-stdout: the single JSON result document
        json.dumps(
            {"status": "ok" if logged else "degraded", "logged": logged, "mode": mode},
            sort_keys=True,
        ),
        flush=True,
    )
    return _EXIT_CODES[mode]


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
