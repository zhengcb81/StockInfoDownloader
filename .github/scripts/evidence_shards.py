"""Print one line per collected pytest-evidence shard for the CI aggregation job.

Kept as a script rather than an inline shell heredoc: a YAML ``run: |`` block
indents its body, so a heredoc terminator cannot sit at column 0, and an inline
``python -c`` version of this is unreadable when a receipt needs diagnosing.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

REQUIRED = ("schema", "role", "platform", "exit_code")


def describe(path: Path) -> str:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return f"{path.name}: unreadable ({type(error).__name__})"
    if not isinstance(record, dict):
        return f"{path.name}: not an evidence object"
    fields = " ".join(f"{key}={record.get(key)}" for key in REQUIRED)
    nodes = len(record.get("node_ids") or [])
    skips = len(record.get("runtime_skips") or [])
    return f"{path.name}: {fields} nodes={nodes} skips={skips}"


def main(argv: list[str]) -> int:
    directory = Path(argv[0] if argv else "sid-evidence")
    shards = sorted(directory.glob("*.json"))
    if not shards:
        print(f"no evidence shards under {directory}", file=sys.stderr)
        return 1
    for path in shards:
        print(describe(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
