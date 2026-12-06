"""B-04: real SID CLI subprocesses must not spawn visible console windows."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from tools.anti_trick_gate_spec.fixtures import assert_no_new_console_windows

ROOT = Path(__file__).resolve().parents[2]


def _cli_env(tmp_path: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), os.environ.get("PYTHONPATH", ""))),
        "RESEARCH_FEEDBACK_STATE_ROOT": str(tmp_path / "state"),
        "SID_DIAGNOSTIC_LOG_DIR": str(tmp_path / "logs"),
    }


def test_real_sid_cli_subprocesses_spawn_no_visible_console_windows(tmp_path: Path):
    env = _cli_env(tmp_path)
    owner_db = tmp_path / "owner.sqlite"
    empty_config = tmp_path / "empty_config.json"
    empty_config.write_text("{}", encoding="utf-8")
    windowless = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def run_real_clis() -> dict[str, int]:
        # 1. Real feedback_owner success (rc=0, JSON stdout)
        owner_ok = subprocess.run(
            [
                sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner",
                "--db", str(owner_db), "get-action", "0" * 64,
            ],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=60,
            creationflags=windowless,
        )
        assert owner_ok.returncode == 0, owner_ok.stderr
        assert json.loads(owner_ok.stdout) == {}

        # 2. Real feedback_owner failure (rc=2, JSON last stderr line)
        owner_fail = subprocess.run(
            [
                sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner",
                "--db", str(owner_db), "triage",
            ],
            cwd=ROOT,
            env=env,
            input="{not-json",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=60,
            creationflags=windowless,
        )
        assert owner_fail.returncode == 2
        assert json.loads(owner_fail.stderr.splitlines()[-1]) == {
            "error": "sid_feedback_action_rejected",
        }

        # 3. Real company_wiki_adapter_cli failure (rc=1, JSON last stderr line)
        adapter_fail = subprocess.run(
            [sys.executable, "-B", "-m", "stockinfo_dl.cli.company_wiki_adapter_cli", "discover"],
            cwd=ROOT,
            env=env,
            input="{not-json",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=60,
            creationflags=windowless,
        )
        assert adapter_fail.returncode == 1
        assert json.loads(adapter_fail.stderr.splitlines()[-1])["status"] == "failed"

        # 4. Real batch_cli success with empty work plan (rc=0)
        batch_ok = subprocess.run(
            [
                sys.executable, "-B", "-m", "stockinfo_dl.cli.batch_cli",
                "--config", str(empty_config),
            ],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=60,
            creationflags=windowless,
        )
        assert batch_ok.returncode == 0, batch_ok.stderr

        return {
            "owner_ok": owner_ok.returncode,
            "owner_fail": owner_fail.returncode,
            "adapter_fail": adapter_fail.returncode,
            "batch_ok": batch_ok.returncode,
        }

    evidence = assert_no_new_console_windows(run_real_clis)
    assert evidence["new_visible_windows"] == 0
    if sys.platform == "win32":
        assert evidence["checked"] is True
