"""Bind the production durable event log to the shared R01-R05 suite."""

from __future__ import annotations

import os
from pathlib import Path
import sys

from src.stockinfo_dl.observability.durable_log import (
    ENV_FALLBACK_DIR,
    ENV_LOG_DIR,
    DurableJsonlLog,
)
from tools.anti_trick_gate_spec.compliance_rollover import assert_rollover_durability

ROOT = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name("log_race_worker.py")


def _worker_factory(index: int, log_dir: Path, events: int):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), os.environ.get("PYTHONPATH", "")))}
    return [sys.executable, "-B", str(WORKER), str(log_dir), str(events)], env


def _writer_factory(path: Path, max_bytes: int):
    return DurableJsonlLog(path, max_bytes=max_bytes, backup_count=30).write


def test_production_log_writer_passes_r01_to_r05(tmp_path: Path):
    probe_env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), os.environ.get("PYTHONPATH", "")))}
    result = assert_rollover_durability(
        writer_factory=_writer_factory,  # required binding for the suite
        worker_cmd_factory=_worker_factory,
        r05_success_cmd=[sys.executable, "-B", "-m", "stockinfo_dl.observability.log_probe", "ok"],
        r05_failure_cmd=[sys.executable, "-B", "-m", "stockinfo_dl.observability.log_probe", "refused"],
        r05_primary_env_var=ENV_LOG_DIR,
        r05_fallback_env_var=ENV_FALLBACK_DIR,
        r05_base_env=probe_env,
        r05_cwd=ROOT,
        work_dir=tmp_path / "rollover",
    )

    assert result["passed"] is True
    scenarios = result["scenarios"]
    assert set(scenarios) == {"R01", "R02", "R03", "R04", "R05"}
    # R01: the event written under a live reader lock survives exactly once.
    assert scenarios["R01"]["sentinel_count"] == 1
    # R02: a transient sharing violation defers rollover; a permanent fault warns once.
    assert scenarios["R02"]["transient_preserved"] is True
    assert 1 <= scenarios["R02"]["permanent_warning_lines"] < 5
    # R04: two real OS processes, 400 unique events, zero loss or duplication.
    assert scenarios["R04"]["records"] == 400
    assert scenarios["R04"]["distinct_pids"] == 2
    assert scenarios["R04"]["archive_files"] >= 5
    # R05: two unavailable directories keep the command's own result.
    assert scenarios["R05"]["success_exit_code"] == 0
    assert scenarios["R05"]["failure_exit_code"] == 3
