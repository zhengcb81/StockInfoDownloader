"""D3 — P5-09 kill during the PDF stream, cold recovery, idempotent re-run.

The loopback server writes the announcement JSON normally and, for the document
request, sends **real headers and half the body** before blocking.  The child is
a real OS process mid-``read``; it is terminated with ``TerminateProcess``
(Windows) or ``SIGKILL`` to the process group (POSIX).

The card's "0 new downloads for an already-finished item" is asserted at the
only place the product expresses it: a completed document URL is never
requested again by the recovery run, and the finished original stays
byte-identical.  The interrupted item is re-fetched, and stale ``.part`` staging
left behind by the kill is cleaned before the retry, exactly as a cold operator
would.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.e2e.p5_harness import (
    PDF_BYTES,
    PDF_PATH,
    PDF_SHA256,
    Loopback,
    descendant_pids,
    discovery_payload,
    fetch_payload,
    one_json,
    page_payload,
    pid_alive,
    read_jsonl,
    run_cli,
    start_cli,
    terminate_tree,
    wait_for,
    write_config,
)

SECOND_DOCUMENT = "900009999"
SECOND_PATH = f"/finalpage/2025-03-20/{SECOND_DOCUMENT}.PDF"
SECOND_BYTES = b"%PDF-1.7\n" + b"p5-sid-second-document-" * 40 + b"\n%%EOF\n"


@pytest.fixture
def loopback():
    server = Loopback().start()
    try:
        yield server
    finally:
        server.stop()


def _second_candidate() -> dict:
    return {
        "candidate_id": f"cninfo:{SECOND_DOCUMENT}",
        "provider_document_id": SECOND_DOCUMENT,
        "title": "600000 2023年年度报告",
        "fiscal_year": 2023,
        "transport_url": f"https://static.cninfo.com.cn{SECOND_PATH}",
    }


def _staged_files(staging: Path) -> list[Path]:
    return sorted(path for path in staging.iterdir() if path.is_file()) if staging.exists() else []


def _final_documents(staging: Path) -> list[Path]:
    return [path for path in _staged_files(staging) if path.suffix.lower() == ".pdf"]


def test_kill_during_the_stream_leaves_no_impostor_and_no_surviving_child(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pdf_mode = "hold"
    loopback.pdf_body = PDF_BYTES
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    proc = start_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    try:
        assert wait_for(lambda: loopback.pdf_started.is_set(), timeout=30), (
            "the transport never started streaming"
        )
        pid = proc.pid
        assert pid_alive(pid), "the child must be alive mid-stream"
        assert descendant_pids(pid) == set(), "the CLI must not spawn child processes"
        # Mid-stream: only the hidden staging part exists, never a PDF.
        assert _final_documents(staging) == []
        assert [path.name.startswith(".sid-") for path in _staged_files(staging)] == [
            True
        ] * len(_staged_files(staging))

        terminate_tree(pid)
        proc.wait(timeout=30)
    finally:
        loopback.pdf_release.set()

    assert proc.returncode != 0
    assert not pid_alive(pid)
    assert descendant_pids(pid) == set(), "no grandchild may survive the kill"

    # No truncated PDF is ever presented as a finished document.
    assert _final_documents(staging) == []
    for residue in _staged_files(staging):
        assert residue.name.startswith(".sid-")
        assert residue.name.endswith(".part")

    # The durable channel the child already fsynced is still valid JSONL.
    events = read_jsonl(tmp_path / "diagnostics" / "diagnostics.jsonl")
    assert events and all(isinstance(event, dict) for event in events)


def test_cold_recovery_finishes_the_interrupted_document_only(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    # 1. One document really completes.
    loopback.pdf_mode = "ok"
    loopback.pdf_body = PDF_BYTES
    first = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    assert first.returncode == 0, first.stderr
    finished = Path(one_json(first.stdout)["receipt"]["staged_path"])
    finished_bytes = finished.read_bytes()
    assert finished_bytes == PDF_BYTES
    assert loopback.pdf_gets_for(PDF_PATH) == 1

    # 2. A second document is interrupted mid-stream and the child is killed.
    loopback.pdf_mode = "hold"
    loopback.pdf_body = SECOND_BYTES
    loopback.pdf_started.clear()
    interrupted = start_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(_second_candidate()),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    try:
        assert wait_for(lambda: loopback.pdf_started.is_set(), timeout=30)
        terminate_tree(interrupted.pid)
        interrupted.wait(timeout=30)
    finally:
        loopback.pdf_release.set()
    assert interrupted.returncode != 0
    assert _final_documents(staging) == [finished]

    # 3. Cold recovery: the operator clears the stale staging part, the
    #    finished original is untouched, and only the interrupted item is
    #    transferred again.
    for residue in _staged_files(staging):
        if residue != finished:
            residue.unlink()
    requests_before = loopback.pdf_gets_for(PDF_PATH)
    loopback.pdf_mode = "ok"

    recovered = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(_second_candidate()),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )

    assert recovered.returncode == 0, recovered.stderr
    receipt = one_json(recovered.stdout)["receipt"]
    recovered_path = Path(receipt["staged_path"])
    assert recovered_path.read_bytes() == SECOND_BYTES
    assert receipt["content_sha256"] == hashlib.sha256(SECOND_BYTES).hexdigest()
    # The already-finished document was never requested again.
    assert loopback.pdf_gets_for(PDF_PATH) == requests_before == 1
    assert finished.read_bytes() == finished_bytes
    assert len(_final_documents(staging)) == 2
    assert list(staging.glob("*.part")) == []


def test_recovery_rerun_is_idempotent_and_duplicates_nothing(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    first = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    assert first.returncode == 0, first.stderr
    staged = Path(one_json(first.stdout)["receipt"]["staged_path"])
    original = staged.read_bytes()
    assert original == PDF_BYTES

    # A re-run of discovery after the interruption-recovery window transfers
    # nothing, and a repeated fetch of the same identity rewrites the same
    # single artifact instead of accumulating a second copy.
    loopback.reset()
    again = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())
    assert again.returncode == 0, again.stderr
    assert loopback.pdf_gets == []

    refetched = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    assert refetched.returncode == 0, refetched.stderr
    final_path = Path(one_json(refetched.stdout)["receipt"]["staged_path"])
    assert final_path == staged
    assert final_path.read_bytes() == original
    assert _final_documents(staging) == [staged]
    assert list(staging.glob("*.part")) == []
    assert one_json(refetched.stdout)["receipt"]["content_sha256"] == PDF_SHA256
