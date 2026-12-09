"""Write durable JSONL events through the production sink from a real process.

Used by the D6 rotation-race case: two independent OS processes append through
``stockinfo_dl.observability.durable_log.DurableJsonlLog`` with a small rollover
budget, so the race is a real production-code race over one file and its
archives.

Usage::

    python rotation_worker.py <log-dir> <event-count> <worker-label> \
        <max-bytes> <backup-count>
"""

from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    log_dir = Path(argv[1])
    count = int(argv[2])
    label = argv[3]
    max_bytes = int(argv[4])
    backup_count = int(argv[5])
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root))
    from src.stockinfo_dl.observability.durable_log import DurableJsonlLog

    sink = DurableJsonlLog(
        log_dir / "diagnostics.jsonl",
        max_bytes=max_bytes,
        backup_count=backup_count,
    )
    for index in range(count):
        written = sink.write(
            {
                "event": "race",
                "worker": label,
                "index": index,
                "filler": "x" * 90,
            }
        )
        if not written:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
