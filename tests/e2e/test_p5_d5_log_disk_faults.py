"""D5 — P5-09 logging / bypass / disk dual-failure resilience.

The configured text sink, the primary durable directory and the fallback
durable directory are all made physically unusable with real read-only blocker
files, then the real CLI runs against the loopback peer:

* the business exit code and the machine ``stdout`` document are unchanged
  (compared against a healthy control run of the same request);
* ``stderr`` carries one accurate warning and nothing else before the protocol;
* no credential from the shared 32-vector adversarial corpus reaches stdout,
  stderr or any file the run wrote;
* a write that cannot complete leaves no ``.tmp`` staging residue behind.

The blocked paths are created with the shared gate package's read-only blocker
helpers (``tools/anti_trick_gate_spec``) — that package is consumed read-only,
never modified.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

from tests.e2e.p5_harness import (
    BOOTSTRAP,
    WORKTREE,
    Loopback,
    discovery_payload,
    error_json,
    one_json,
    page_payload,
    run_cli,
    write_config,
)
from tests.native_process_fixture import native_run
from tools.anti_trick_gate_spec.compliance_redaction import (
    BENIGN_CASES,
    REDACTION_VECTORS,
)
from tools.anti_trick_gate_spec.fixtures import (
    create_readonly_dir_blocker,
    remove_readonly_dir_blocker,
)


@pytest.fixture
def loopback():
    server = Loopback().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def blockers():
    created: list[Path] = []

    def block(path: Path) -> Path:
        created.append(path)
        return create_readonly_dir_blocker(path)

    try:
        yield block
    finally:
        for path in created:
            remove_readonly_dir_blocker(path)


def _files_under(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


def _text_of(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def test_dual_readonly_log_targets_keep_the_business_result(
    tmp_path: Path, loopback: Loopback, blockers
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    healthy_root = tmp_path / "healthy"
    healthy_root.mkdir()
    healthy_config = write_config(healthy_root)
    healthy = run_cli(
        healthy_root, config=healthy_config, loopback=loopback, payload=discovery_payload()
    )
    assert healthy.returncode == 0, healthy.stderr

    blocked_log = blockers(tmp_path / "blocked-log" / "adapter.log")
    blocked_primary = blockers(tmp_path / "blocked-primary" / "diagnostics")
    blocked_fallback = blockers(tmp_path / "blocked-fallback" / "diagnostics")
    config_data = json.loads(config.read_text(encoding="utf-8"))
    config_data["logging"]["log_file"] = str(blocked_log)
    config.write_text(json.dumps(config_data), encoding="utf-8", newline="\n")

    faulted = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(),
        env_extra={
            "SID_DIAGNOSTIC_LOG_DIR": str(blocked_primary),
            "SID_DIAGNOSTIC_FALLBACK_DIR": str(blocked_fallback),
        },
    )

    # The business outcome and the machine protocol are byte-comparable.
    assert faulted.returncode == healthy.returncode == 0
    assert one_json(faulted.stdout) == one_json(healthy.stdout)
    assert "\n" not in faulted.stdout
    # One accurate warning, before the protocol, and no traceback chatter.
    lines = [line for line in faulted.stderr.splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0].startswith("warning: diagnostic event log unavailable (")
    # A refused write leaves no staging residue.
    assert [path for path in tmp_path.rglob("*.tmp")] == []


def test_primary_readonly_falls_back_to_the_writable_diagnostic_dir(
    tmp_path: Path, loopback: Loopback, blockers
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    blocked_primary = blockers(tmp_path / "blocked-primary" / "diagnostics")
    fallback = tmp_path / "diagnostics-fallback"

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(),
        env_extra={
            "SID_DIAGNOSTIC_LOG_DIR": str(blocked_primary),
            "SID_DIAGNOSTIC_FALLBACK_DIR": str(fallback),
        },
    )

    assert proc.returncode == 0, proc.stderr
    assert one_json(proc.stdout)["status"] == "ok"
    events = (fallback / "diagnostics.jsonl").read_text(encoding="utf-8").splitlines()
    assert events, "the durable event must land in the writable fallback"
    assert all(json.loads(line) for line in events if line.strip())
    # The blocked primary is untouched: it is still the read-only blocker file.
    assert blocked_primary.read_text(encoding="utf-8").startswith("s6-readonly-dir-blocker")


def test_the_full_credential_corpus_never_reaches_stdout_stderr_or_disk(
    tmp_path: Path, loopback: Loopback
) -> None:
    """Every adversarial vector, carried by a typed refusal into a real launch.

    The request ``mode`` hint is echoed by the refusal, so all 32 corpus samples
    travel from an attacker-supplied value through the production redactor into
    the machine channel and every file the run writes.  Per-sample fidelity of
    the corpus itself (and the four benign controls) is asserted separately
    against the shipped redactor in its own process.
    """
    config = write_config(tmp_path)
    # A separator that is not a folded continuation keeps each sample's own
    # header context intact inside the single carrier string.
    samples = " | ".join(vector.sample for vector in REDACTION_VECTORS)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(mode=samples),
    )

    assert proc.returncode != 0
    assert proc.stdout == ""
    error = error_json(proc.stderr)["error"]
    assert error["type"] == "ValueError"
    assert "<redacted>" in error["message"]
    assert loopback.total_requests == 0

    surfaces = {"stdout": proc.stdout, "stderr": proc.stderr}
    for path in _files_under(tmp_path):
        surfaces[str(path)] = _text_of(path)
    for name, text in surfaces.items():
        for vector in REDACTION_VECTORS:
            for secret in vector.forbidden_substrings:
                assert secret not in text, f"{vector.vector_id} leaked into {name}"


def test_the_shipped_redactor_cleans_every_vector_and_keeps_benign_text(
    tmp_path: Path,
) -> None:
    """The shared corpus against the shipped redactor, in its own OS process."""
    code = (
        "import json, sys\n"
        "from src.stockinfo_dl.observability.redaction import redact\n"
        "samples = json.loads(sys.stdin.read())\n"
        "json.dump([redact(text) for text in samples], sys.stdout)\n"
    )
    samples = [vector.sample for vector in REDACTION_VECTORS] + [
        case.sample for case in BENIGN_CASES
    ]
    proc = native_run(
        [sys.executable, "-B", "-c", code],
        input=json.dumps(samples),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(tmp_path),
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join((str(BOOTSTRAP), str(WORKTREE))),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        timeout=120,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    redacted = json.loads(proc.stdout)
    vector_outputs = redacted[: len(REDACTION_VECTORS)]
    benign_outputs = redacted[len(REDACTION_VECTORS) :]
    for vector, output in zip(REDACTION_VECTORS, vector_outputs):
        for secret in vector.forbidden_substrings:
            assert secret not in output, f"{vector.vector_id} survived the shipped redactor"
    for case, output in zip(BENIGN_CASES, benign_outputs):
        for required in case.required_substrings:
            assert required in output, f"{case.case_id} was over-redacted"


def test_a_log_failure_never_masks_the_real_upstream_failure(
    tmp_path: Path, loopback: Loopback, blockers
) -> None:
    config = write_config(tmp_path)
    blocked_log = blockers(tmp_path / "blocked-log" / "adapter.log")
    blocked_primary = blockers(tmp_path / "blocked-primary" / "diagnostics")
    blocked_fallback = blockers(tmp_path / "blocked-fallback" / "diagnostics")
    config_data = json.loads(config.read_text(encoding="utf-8"))
    config_data["logging"]["log_file"] = str(blocked_log)
    config.write_text(json.dumps(config_data), encoding="utf-8", newline="\n")
    loopback.page_body = b"<html>not json</html>"

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(),
        env_extra={
            "SID_DIAGNOSTIC_LOG_DIR": str(blocked_primary),
            "SID_DIAGNOSTIC_FALLBACK_DIR": str(blocked_fallback),
        },
    )

    assert proc.returncode != 0
    assert proc.stdout == ""
    # The structured failure is the last stderr line; the warning is before it.
    lines = [line for line in proc.stderr.splitlines() if line.strip()]
    assert lines[0].startswith("warning: diagnostic event log unavailable (")
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "schema_drift"
    assert error["retryable"] is False
    assert [path for path in tmp_path.rglob("*.tmp")] == []
