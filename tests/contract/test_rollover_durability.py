"""Bind the production durable event log to the shared R01-R05 suite."""

from __future__ import annotations

import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from src.stockinfo_dl.observability import durable_log
from src.stockinfo_dl.observability.durable_log import (
    ENV_FALLBACK_DIR,
    ENV_LOG_DIR,
    EVENT_FILE,
    DurableJsonlLog,
)
from src.stockinfo_dl.observability.logger import EntryOutcome, entry_logging, machine_logging
from tools.anti_trick_gate_spec.compliance_rollover import assert_rollover_durability
from tools.anti_trick_gate_spec.fixtures import (
    create_readonly_dir_blocker,
    remove_readonly_dir_blocker,
)

ROOT = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name("log_race_worker.py")


def _worker_factory(index: int, log_dir: Path, events: int):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), os.environ.get("PYTHONPATH", "")))}
    return [sys.executable, "-B", str(WORKER), str(log_dir), str(events)], env


def _writer_factory(path: Path, max_bytes: int):
    return DurableJsonlLog(path, max_bytes=max_bytes, backup_count=30).write


def _cli_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), os.environ.get("PYTHONPATH", ""))),
        "RESEARCH_FEEDBACK_STATE_ROOT": str(tmp_path / "state"),
        **extra,
    }


def test_production_log_writer_passes_r01_to_r05(tmp_path: Path):
    owner_db = tmp_path / "r05-owner.sqlite"
    cli_env = _cli_env(tmp_path)
    result = assert_rollover_durability(
        writer_factory=_writer_factory,  # required binding for the suite
        worker_cmd_factory=_worker_factory,
        r05_success_cmd=[
            sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner",
            "--db", str(owner_db), "get-action", "0" * 64,
        ],
        r05_failure_cmd=[
            sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner",
            "--db", str(owner_db), "triage",
        ],
        r05_primary_env_var=ENV_LOG_DIR,
        r05_fallback_env_var=ENV_FALLBACK_DIR,
        r05_base_env=cli_env,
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
    # R05: two unavailable directories keep the real feedback_owner CLI's exit codes.
    assert scenarios["R05"]["success_exit_code"] == 0
    assert scenarios["R05"]["failure_exit_code"] == 2


def test_real_clis_preserve_stderr_json_contract_under_dual_readonly_logs(tmp_path: Path):
    primary = create_readonly_dir_blocker(tmp_path / "ro_primary")
    fallback = create_readonly_dir_blocker(tmp_path / "ro_fallback")
    owner_db = tmp_path / "owner.sqlite"
    windowless = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        ro_env = _cli_env(
            tmp_path,
            **{ENV_LOG_DIR: str(primary), ENV_FALLBACK_DIR: str(fallback)},
        )
        adapter_proc = subprocess.run(
            [sys.executable, "-B", "-m", "stockinfo_dl.cli.company_wiki_adapter_cli", "discover"],
            cwd=ROOT,
            env=ro_env,
            input="{not-json",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            creationflags=windowless,
        )
        assert adapter_proc.returncode == 1
        assert adapter_proc.stdout == ""
        adapter_lines = adapter_proc.stderr.splitlines()
        assert json.loads(adapter_lines[-1])["status"] == "failed"
        adapter_warnings = [ln for ln in adapter_lines if ln.startswith("warning:")]
        assert len(adapter_warnings) == 1
        assert not adapter_lines[-1].startswith("warning:")

        triage_proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner",
                "--db", str(owner_db), "triage",
            ],
            cwd=ROOT,
            env=ro_env,
            input="{not-json",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            creationflags=windowless,
        )
        assert triage_proc.returncode == 2
        assert triage_proc.stdout == ""
        triage_lines = triage_proc.stderr.splitlines()
        assert json.loads(triage_lines[-1]) == {"error": "sid_feedback_action_rejected"}
        triage_warnings = [ln for ln in triage_lines if ln.startswith("warning:")]
        assert len(triage_warnings) == 1
        assert not triage_lines[-1].startswith("warning:")

        ok_proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner",
                "--db", str(owner_db), "get-action", "0" * 64,
            ],
            cwd=ROOT,
            env=ro_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            creationflags=windowless,
        )
        assert ok_proc.returncode == 0
        assert json.loads(ok_proc.stdout) == {}
        ok_warnings = [ln for ln in ok_proc.stderr.splitlines() if ln.startswith("warning:")]
        assert len(ok_warnings) == 1
    finally:
        remove_readonly_dir_blocker(primary)
        remove_readonly_dir_blocker(fallback)

    # Verify writable durable sink records accurate outcomes for each CLI path.
    writable = tmp_path / "writable_diag"
    writable.mkdir()
    w_env = _cli_env(tmp_path, **{ENV_LOG_DIR: str(writable), ENV_FALLBACK_DIR: str(writable)})
    subprocess.run(
        [sys.executable, "-B", "-m", "stockinfo_dl.cli.company_wiki_adapter_cli", "discover"],
        cwd=ROOT, env=w_env, input="{not-json", capture_output=True, text=True,
        encoding="utf-8", timeout=30, creationflags=windowless,
    )
    subprocess.run(
        [sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner", "--db", str(owner_db), "triage"],
        cwd=ROOT, env=w_env, input="{not-json", capture_output=True, text=True,
        encoding="utf-8", timeout=30, creationflags=windowless,
    )
    subprocess.run(
        [sys.executable, "-B", "-m", "stockinfo_dl.cli.feedback_owner", "--db", str(owner_db), "get-action", "0" * 64],
        cwd=ROOT, env=w_env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", timeout=30, creationflags=windowless,
    )
    events = [
        json.loads(line)
        for line in (writable / EVENT_FILE).read_text(encoding="utf-8").splitlines()
    ]
    exit_outcomes = [
        (ev["entry"], ev["outcome"], ev.get("exit_code"))
        for ev in events
        if ev["outcome"] != "started"
    ]
    assert ("adapter", "failed", 1) in exit_outcomes
    assert ("feedback-owner", "refused", 2) in exit_outcomes
    assert ("feedback-owner", "finished", 0) in exit_outcomes


def test_durable_emit_caches_sink_dedups_warnings_and_suppresses_post_wire_chatter(
    tmp_path: Path, monkeypatch,
):
    primary = create_readonly_dir_blocker(tmp_path / "cache_primary")
    fallback = create_readonly_dir_blocker(tmp_path / "cache_fallback")
    try:
        monkeypatch.setenv(ENV_LOG_DIR, str(primary))
        monkeypatch.setenv(ENV_FALLBACK_DIR, str(fallback))
        sink_a = durable_log.diagnostic_log()
        sink_b = durable_log.diagnostic_log()
        assert sink_a is not None and sink_a is sink_b

        captured = io.StringIO()
        monkeypatch.setattr(sys, "stderr", captured)
        for seq in range(5):
            assert durable_log.emit({"event": "dedup", "seq": seq}) is False
        warning_lines = [ln for ln in captured.getvalue().splitlines() if ln.startswith("warning:")]
        assert len(warning_lines) == 1

        # Mid-run failure in machine mode: durable dir starts writable, then fails before exit.
        live_dir = tmp_path / "live_diag"
        live_dir.mkdir()
        monkeypatch.setenv(ENV_LOG_DIR, str(live_dir))
        monkeypatch.setenv(ENV_FALLBACK_DIR, str(live_dir))
        sink_live = durable_log.diagnostic_log()
        assert sink_live is not None and sink_live is not sink_a

        wire_stderr = io.StringIO()
        monkeypatch.setattr(sys, "stderr", wire_stderr)
        mid_blocker = create_readonly_dir_blocker(tmp_path / "mid_blocker")
        try:
            outcome = EntryOutcome()
            with machine_logging(), entry_logging(
                "adapter", ("run-1", "try-1"), "test-v1", tmp_path / "state",
                console=False, outcome=outcome,
            ):
                # Swap to a fresh unwritable path mid-run after start succeeded,
                # then emit terminal JSON; exit logging must stay silent on stderr.
                monkeypatch.setenv(ENV_LOG_DIR, str(mid_blocker))
                monkeypatch.setenv(ENV_FALLBACK_DIR, str(mid_blocker))
                sys.stderr.write('{"status":"failed"}\n')
                outcome.record(1)
            lines = wire_stderr.getvalue().splitlines()
            assert lines == ['{"status":"failed"}']
        finally:
            remove_readonly_dir_blocker(mid_blocker)
    finally:
        remove_readonly_dir_blocker(primary)
        remove_readonly_dir_blocker(fallback)


def test_rotate_preserves_historical_archives_under_shared_read_lock(tmp_path: Path):
    log_dir = tmp_path / "archive_preserve"
    log_dir.mkdir()
    diag = log_dir / "diag.jsonl"
    writer = DurableJsonlLog(diag, max_bytes=256, backup_count=3)

    # Seed active log plus three distinct historical archives.
    diag.write_text('{"event":"active_seed","pad":"' + "a" * 220 + '"}\n', encoding="utf-8")
    expected_archives = {}
    for idx in (1, 2, 3):
        archive = log_dir / f"diag.jsonl.{idx}"
        content = (f'{{"event":"archive_{idx}","generation":{idx}}}\n').encode("utf-8")
        archive.write_bytes(content)
        expected_archives[idx] = content

    if sys.platform == "win32":
        # Real Windows shared read lock on active diag.jsonl (blocks os.replace with WinError 32).
        with diag.open("rb"):
            for seq in range(6):
                assert writer.write({"event": f"win_locked_{seq}", "pad": "x" * 200}) is True
        for idx, expected in expected_archives.items():
            assert (log_dir / f"diag.jsonl.{idx}").read_bytes() == expected
        active_text = diag.read_text(encoding="utf-8")
        for seq in range(6):
            assert f"win_locked_{seq}" in active_text

    # Cross-platform proof: locking ONLY active diag.jsonl during os.replace must never shift .1/.2/.3.
    real_replace = os.replace
    active_resolved = diag.resolve()

    def _lock_active_only(src, dst):
        if Path(src).resolve() == active_resolved:
            if sys.platform == "win32":
                raise PermissionError(errno.EACCES, "sharing violation", str(src), 32)
            raise PermissionError(errno.EAGAIN, "active file locked", str(src))
        return real_replace(src, dst)

    with patch("os.replace", side_effect=_lock_active_only):
        for seq in range(6):
            assert writer.write({"event": f"locked_cross_{seq}", "pad": "y" * 200}) is True

    for idx, expected in expected_archives.items():
        assert (log_dir / f"diag.jsonl.{idx}").read_bytes() == expected
    active_text = diag.read_text(encoding="utf-8")
    for seq in range(6):
        assert f"locked_cross_{seq}" in active_text


def test_durable_log_write_redacts_secrets_on_disk(tmp_path: Path):
    target = tmp_path / "redacted" / EVENT_FILE
    writer = DurableJsonlLog(target)
    ok = writer.write(
        {
            "event": "auth_probe",
            "header": "Authorization: Bearer synth_durable_bearer_987654",
            "url": "https://synth_user:synth_pass_54321@api.example.invalid/x",
            "password": "synth_raw_password_99",
            "nested": {
                "items": [
                    "Cookie: sid=synth_nested_cookie_77",
                    ("https://u:synth_tuple_pwd_88@host.invalid/y",),
                ],
            },
        }
    )
    assert ok is True
    raw = target.read_text(encoding="utf-8")
    for secret in (
        "synth_durable_bearer_987654",
        "synth_pass_54321",
        "synth_raw_password_99",
        "synth_nested_cookie_77",
        "synth_tuple_pwd_88",
    ):
        assert secret not in raw
    parsed = json.loads(raw.strip())
    assert parsed["header"] == "Authorization: <redacted>"
    assert parsed["url"] == "https://<redacted>@api.example.invalid/x"
    assert parsed["password"] == "<redacted>"
    assert parsed["nested"]["items"][0] == "Cookie: <redacted>"
    assert parsed["nested"]["items"][1] == ["https://<redacted>@host.invalid/y"]
