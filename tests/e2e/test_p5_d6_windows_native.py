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
* an atomic publish under a real Windows sharing hold is retried and succeeds
  without the destination ever disappearing (no ``unlink``-then-``replace``
  window), while a hold that never lifts is refused with the original intact.

The symlink-specific claim in the card is reported honestly: creating a symlink
needs a privilege the CI runner may not grant, so the deterministic
cross-platform blocker is "an existing directory at the log path", and the
"never write through a foreign path" property is asserted on the directory
contents instead of on a link target.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from tests.e2e.p5_harness import (
    PDF_BYTES,
    PDF_SHA256,
    WORKTREE,
    Loopback,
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
from tools.anti_trick_gate_spec.fixtures import (
    assert_no_new_console_windows,
    run_multiprocess_rotation_race,
)

WORKER = WORKTREE / "tests" / "fixtures" / "p5_offline" / "rotation_worker.py"
SECOND_BYTES = b"%PDF-1.7\n" + b"p5-sid-d6-replacement-" * 40 + b"\n%%EOF\n"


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


def test_hash_percent_and_deep_path_staging_round_trips(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "stage#a%b" / ("d" * 40) / ("e" * 40) / "final%dir#x"
    assert len(str(staging.resolve())) > 120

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
    assert list(staging.glob("*.part")) == []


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

    from tests.e2e.p5_harness import discovery_payload

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    # The unusable sink is refused, the business answer is unchanged.
    assert proc.returncode == 0, proc.stderr
    assert one_json(proc.stdout)["status"] == "ok"
    assert "\n" not in proc.stdout
    assert sorted(path.name for path in log_path.iterdir()) == ["keep.txt"]
    assert marker.read_text(encoding="utf-8") == "untouched"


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
    return start_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )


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
        out, err = (proc.stdout.read(), proc.stderr.read())
        proc.wait(timeout=60)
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
        out, err = (proc.stdout.read(), proc.stderr.read())
        proc.wait(timeout=60)
    finally:
        if handle is not None:
            handle.close()
        loopback.pdf_release.set()

    if os.name == "nt":
        assert proc.returncode != 0
        assert out == ""
        # A hold that never lifts is an ordinary transport failure, reported with
        # its stable code instead of a crash, and the original is never touched.
        assert error_json(err)["error"]["code"] == "upstream_unavailable"
        assert destination.read_bytes() == original
        assert destination.stat().st_mtime_ns == original_mtime
    else:
        # No sharing violation exists on POSIX: the atomic publish completes.
        assert proc.returncode == 0, err
        assert destination.read_bytes() == SECOND_BYTES
    assert list(staging.glob("*.part")) == []
    assert pid_alive(proc.pid) is False
