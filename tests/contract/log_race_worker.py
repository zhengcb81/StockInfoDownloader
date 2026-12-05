"""Race worker for the R04 dual-OS-process rollover scenario.

Invoked as a real OS subprocess by ``test_rollover_durability.py``; it writes
``count`` uniquely keyed events through the production durable writer so the
compliance suite can cold-read the whole file family afterwards.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from stockinfo_dl.observability.durable_log import DurableJsonlLog  # noqa: E402


def main(argv: list[str]) -> int:
    log_dir, count = Path(argv[0]), int(argv[1])
    writer = DurableJsonlLog(log_dir / "race.jsonl", max_bytes=2048, backup_count=40)
    pid = os.getpid()
    for seq in range(count):
        if not writer.write({"pid": pid, "seq": seq, "pad": "r" * 40}):
            print(f"write failed at seq={seq}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
