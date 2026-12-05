"""B-04: real subprocesses must not spawn visible console windows."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from tools.anti_trick_gate_spec.fixtures import assert_no_new_console_windows

ROOT = Path(__file__).resolve().parents[2]


def _probe_env(tmp_path: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), os.environ.get("PYTHONPATH", ""))),
        "SID_DIAGNOSTIC_LOG_DIR": str(tmp_path / "logs"),
    }


def test_log_probe_subprocess_spawns_no_visible_console_window(tmp_path: Path):
    command = [sys.executable, "-B", "-m", "stockinfo_dl.observability.log_probe", "ok"]

    def run_probe() -> int:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=_probe_env(tmp_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert completed.returncode == 0, completed.stderr
        return completed.returncode

    evidence = assert_no_new_console_windows(run_probe)
    assert evidence["new_visible_windows"] == 0
    if sys.platform == "win32":
        assert evidence["checked"] is True
