"""D6 — P5-09 native Windows semantics, exercised through real OS processes.

Covered here:

* the child process tree creates **zero** new visible console windows
  (``EnumWindows`` over the live descendant PIDs on Windows; the shared helper
  reports ``checked=False`` on POSIX and the assertion still demands zero);
* a staging directory containing ``#``, ``%`` and a deep component round-trips a
  streamed document with the measured hash intact;
* two independent OS processes race the production durable sink's rollover with
  a 2 KiB budget: zero lost records, zero corrupt lines, zero orphan PIDs;
* a directory in place of the configured log file is a permanent refusal that
  cannot lose the business result, and its contents are never written through;
* that refusal is an **OS-level** fact proven from the production sink
  constructor (``PermissionError``/errno 13 on Windows, ``IsADirectoryError``/
  errno 21 on POSIX), and a symlink whose target is a directory can never become
  a sink — when the platform grants symlink creation the link is refused and the
  real directory gains no file, and when it does not that OS fact (WinError 1314)
  is asserted instead;
* an atomic publish under a real Windows sharing hold is retried and succeeds
  without the destination ever disappearing (no ``unlink``-then-``replace``
  window), while a hold that never lifts is refused with the native
  ``WinError 5/32/33`` cause and the original intact.

The symlink claim is therefore covered by an OS capability branch rather than a
skip: the privilege-gated path is asserted when available and its absence is
itself asserted when not.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time

import pytest

from tests.e2e.p5_harness import (
    PDF_BYTES,
    PDF_SHA256,
    WORKTREE,
    Loopback,
    cli_env,
    discovery_payload,
    error_json,
    fetch_payload,
    one_json,
    page_payload,
    pid_alive,
    run_cli,
    start_cli,
    wait_for,
    write_config,
)
from tests.native_process_fixture import native_run
from tools.anti_trick_gate_spec.fixtures import (
    assert_no_new_console_windows,
    run_multiprocess_rotation_race,
)

WORKER = WORKTREE / "tests" / "fixtures" / "p5_offline" / "rotation_worker.py"
SECOND_BYTES = b"%PDF-1.7\n" + b"p5-sid-d6-replacement-" * 40 + b"\n%%EOF\n"

# Exercise the production sink constructor directly: the CLI deliberately keeps
# an unusable sink quiet on the machine channel, so the OS-level refusal is
# observed from the owner that raises it.
_LOGGER_PROBE = (
    "import json, sys\n"
    "from src.stockinfo_dl.observability.logger import setup_logger\n"
    "try:\n"
    "    setup_logger(log_file=sys.argv[1], console=False)\n"
    "except OSError as exc:\n"
    "    print(json.dumps({'type': type(exc).__name__, 'errno': exc.errno,"
    " 'winerror': getattr(exc, 'winerror', None)}))\n"
    "else:\n"
    "    print(json.dumps({'type': 'none'}))\n"
)


@pytest.fixture
def loopback():
    server = Loopback().start()
    try:
        yield server
    finally:
        server.stop()


def test_child_process_tree_opens_no_visible_console_window(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)

    from tests.e2e.p5_harness import discovery_payload

    outcome = assert_no_new_console_windows(
        lambda: run_cli(
            tmp_path, config=config, loopback=loopback, payload=discovery_payload()
        )
    )

    assert outcome["new_visible_windows"] == 0
    proc = outcome["result"]
    assert proc.returncode == 0, proc.stderr
    if sys.platform == "win32":
        assert outcome["checked"] is True
        assert outcome["polls"] > 0


def test_hash_percent_and_long_path_staging_round_trips(
    tmp_path: Path, loopback: Loopback
) -> None:
    """A genuine >= 260-char staging path containing ``#`` and ``%`` round-trips.

    On Windows the extended-length prefix (``\\\\?\\``) exercises paths beyond
    classic ``MAX_PATH`` (260 chars) even when ``LongPathsEnabled`` is off.
    """
    config = write_config(tmp_path)
    base = tmp_path.resolve() / "stage#a%b"
    nested = base / ("a" * 80) / ("b" * 80) / ("c" * 80)
    assert len(str(nested)) >= 260, len(str(nested))
    if os.name == "nt":
        staging = Path(f"\\\\?\\{nested}")
        cleanup_root = Path(f"\\\\?\\{base}")
    else:
        staging = nested
        cleanup_root = base

    try:
        proc = run_cli(
            tmp_path,
            config=config,
            loopback=loopback,
            payload=fetch_payload(),
            action="fetch",
            extra_args=("--staging-dir", str(staging)),
        )

        assert proc.returncode == 0, proc.stderr
        receipt = one_json(proc.stdout)["receipt"]
        staged = Path(receipt["staged_path"])
        assert staged.is_file()
        assert staged.resolve().is_relative_to(staging.resolve())
        assert staged.read_bytes() == PDF_BYTES
        assert receipt["content_sha256"] == PDF_SHA256
        assert "#" in str(staged) and "%" in str(staged)
        raw_staged = str(staged)
        logical_len = (
            len(raw_staged[4:]) if raw_staged.startswith("\\\\?\\") else len(raw_staged)
        )
        assert logical_len >= 260, (logical_len, raw_staged)
        assert list(staging.glob("*.part")) == []
    finally:
        # Remove the >= 260 subtree via the extended-length path so pytest's
        # tmp_path teardown succeeds even when Windows LongPathsEnabled is off.
        shutil.rmtree(str(cleanup_root), ignore_errors=True)


def test_two_os_processes_race_the_rotating_durable_log(tmp_path: Path) -> None:
    log_dir = tmp_path / "race-logs"
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    def factory(index: int, target: Path, events: int):
        return (
            [
                sys.executable, "-B", str(WORKER), str(target), str(events),
                f"w{index}", "4096", "24",
            ],
            env,
        )

    result = run_multiprocess_rotation_race(
        factory, log_dir, workers=2, events_per_worker=150, timeout_s=120.0
    )

    assert result.corrupt_lines == ()
    assert result.orphan_pids == ()
    seen = {(record["worker"], record["index"]) for record in result}
    assert len(seen) == 300, "a rollover race must lose no record"
    assert len(result.primary_files) + len(result.archive_files) > 2, (
        "the small rollover budget must have produced archives"
    )


def test_directory_in_place_of_the_log_file_is_refused_without_losing_the_result(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    log_path = tmp_path / "logs" / "adapter.log"
    log_path.mkdir(parents=True)
    marker = log_path / "keep.txt"
    marker.write_text("untouched", encoding="utf-8", newline="\n")
    config_data = json.loads(config.read_text(encoding="utf-8"))
    config_data["logging"]["log_file"] = str(log_path)
    config.write_text(json.dumps(config_data), encoding="utf-8", newline="\n")

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    # The unusable sink is refused, the business answer is unchanged.
    assert proc.returncode == 0, proc.stderr
    assert one_json(proc.stdout)["status"] == "ok"
    assert "\n" not in proc.stdout
    assert sorted(path.name for path in log_path.iterdir()) == ["keep.txt"]
    assert marker.read_text(encoding="utf-8") == "untouched"


def _logger_probe(root: Path, loopback: Loopback, target: Path) -> dict:
    """Ask the production sink constructor to open ``target`` in a real process."""
    proc = native_run(
        [sys.executable, "-B", "-c", _LOGGER_PROBE, str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(root),
        env=cli_env(root, loopback.base),
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_a_directory_log_target_is_refused_at_the_os_layer(
    tmp_path: Path, loopback: Loopback
) -> None:
    """The refusal is an OS-level one, not a silenced exception.

    ``PermissionError``/errno 13 on Windows (access denied) and
    ``IsADirectoryError``/errno 21 on POSIX are the same permanent fault the CLI
    degrades from; nothing is ever written through the target.
    """
    target = tmp_path / "logs" / "adapter.log"
    target.mkdir(parents=True)
    marker = target / "keep.txt"
    marker.write_text("untouched", encoding="utf-8", newline="\n")

    outcome = _logger_probe(tmp_path, loopback, target)

    assert outcome["type"] in {"PermissionError", "IsADirectoryError"}, outcome
    assert outcome["errno"] in {13, 21}, outcome
    # A Windows access denial may surface as WinError 5 or as plain errno 13.
    assert outcome["winerror"] in (None, 5, 32, 33), outcome
    assert sorted(path.name for path in target.iterdir()) == ["keep.txt"]
    assert marker.read_text(encoding="utf-8") == "untouched"


def test_a_symlinked_directory_log_target_is_never_written_through(
    tmp_path: Path, loopback: Loopback
) -> None:
    """A link whose target is a directory cannot become a log sink.

    Creating a symlink needs ``SeCreateSymbolicLinkPrivilege`` on Windows, which
    an unelevated runner may not hold.  When it is granted, the link is refused
    and the real directory gains no file; when it is not, that OS fact is
    asserted and the equivalent directory refusal stands in — the case never
    skips.
    """
    real_dir = tmp_path / "real-log-dir"
    real_dir.mkdir()
    link = tmp_path / "link-log" / "adapter.log"
    link.parent.mkdir()

    try:
        os.symlink(real_dir, link, target_is_directory=True)
    except OSError as exc:
        if os.name == "nt":
            assert getattr(exc, "winerror", None) == 1314, exc
        outcome = _logger_probe(tmp_path, loopback, real_dir)
        assert outcome["type"] in {"PermissionError", "IsADirectoryError"}, outcome
        return

    assert link.is_symlink()
    outcome = _logger_probe(tmp_path, loopback, link)
    assert outcome["type"] in {"PermissionError", "IsADirectoryError"}, outcome
    assert sorted(path.name for path in real_dir.iterdir()) == []
    assert link.is_symlink(), "the refusal must not replace the link itself"


def _store_original(tmp_path: Path, loopback: Loopback, config: Path, staging: Path) -> Path:
    loopback.pdf_mode = "ok"
    loopback.pdf_body = PDF_BYTES
    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    assert proc.returncode == 0, proc.stderr
    return Path(one_json(proc.stdout)["receipt"]["staged_path"])


def _hold_fetch(tmp_path: Path, loopback: Loopback, config: Path, staging: Path):
    """Start a fetch that blocks mid-body with the next document's bytes."""
    loopback.pdf_mode = "hold"
    loopback.pdf_body = SECOND_BYTES
    loopback.pdf_started.clear()
    loopback.pdf_release.clear()
    proc = start_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    proc.stdin = None
    return proc


def test_atomic_publish_is_retried_under_a_real_sharing_hold(
    tmp_path: Path, loopback: Loopback
) -> None:
    """The publish survives a destination held without delete sharing.

    On Windows the first ``os.replace`` attempts fail with a sharing violation
    and the bounded retry budget is what makes the publish succeed; on POSIX the
    rename is legal and succeeds immediately.  Either way the destination must
    never disappear before it is replaced.
    """
    config = write_config(tmp_path)
    staging = tmp_path / "staging"
    destination = _store_original(tmp_path, loopback, config, staging)

    missing: list[str] = []
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            if not destination.exists():
                missing.append(str(destination))
            stop.wait(0.005)

    watcher = threading.Thread(target=watch, name="p5-dst-watch", daemon=True)
    watcher.start()
    proc = _hold_fetch(tmp_path, loopback, config, staging)
    try:
        assert wait_for(lambda: loopback.pdf_started.is_set(), timeout=30)
        handle = destination.open("rb")
        try:
            # Publish the rest of the body while the destination is held without
            # delete sharing: the child's first replace attempts must fail.
            loopback.pdf_release.set()
            time.sleep(0.06)
        finally:
            handle.close()
        out, err = proc.communicate(timeout=60)
    finally:
        stop.set()
        watcher.join(timeout=5)
        loopback.pdf_release.set()

    assert proc.returncode == 0, err
    receipt = one_json(out)["receipt"]
    assert receipt["content_sha256"] == hashlib.sha256(SECOND_BYTES).hexdigest()
    assert destination.read_bytes() == SECOND_BYTES
    assert missing == [], "the destination must never disappear before it is replaced"


def test_atomic_publish_refuses_a_hold_that_never_lifts_and_keeps_the_original(
    tmp_path: Path, loopback: Loopback
) -> None:
    """A permanent Windows sharing hold is refused; POSIX has no such conflict.

    Windows refuses to rename over a destination opened without delete sharing,
    so the bounded retry budget is exhausted and the operation fails with the
    original untouched.  POSIX permits the rename, so the same code publishes
    atomically — both outcomes are asserted instead of one being faked.
    """
    config = write_config(tmp_path)
    staging = tmp_path / "staging"
    destination = _store_original(tmp_path, loopback, config, staging)
    original = destination.read_bytes()
    original_mtime = destination.stat().st_mtime_ns

    proc = _hold_fetch(tmp_path, loopback, config, staging)
    handle = None
    try:
        assert wait_for(lambda: loopback.pdf_started.is_set(), timeout=30)
        handle = destination.open("rb")
        loopback.pdf_release.set()
        out, err = proc.communicate(timeout=60)
    finally:
        if handle is not None:
            handle.close()
        loopback.pdf_release.set()

    if os.name == "nt":
        assert proc.returncode != 0
        assert out == ""
        # A hold that never lifts is an ordinary transport failure, reported with
        # its stable code instead of a crash.  The native cause is a real Win32
        # sharing/access denial (5/32/33) on the .part -> document rename.
        error = error_json(err)["error"]
        assert error["code"] == "upstream_unavailable"
        message = error["message"]
        assert any(
            marker in message for marker in ("WinError 5", "WinError 32", "WinError 33")
        ), message
        assert ".part" in message
        assert destination.read_bytes() == original
        assert destination.stat().st_mtime_ns == original_mtime
    else:
        # No sharing violation exists on POSIX: the atomic publish completes.
        assert proc.returncode == 0, err
        assert destination.read_bytes() == SECOND_BYTES
    assert list(staging.glob("*.part")) == []
    assert pid_alive(proc.pid) is False
