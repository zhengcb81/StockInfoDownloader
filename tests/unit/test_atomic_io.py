"""Unit tests for shared atomic I/O, fsync durability, and WinError {5, 32, 33} retry."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import threading
import urllib.request

import pytest

from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
from src.stockinfo_dl.adapters.storage import JsonStorage
from src.stockinfo_dl.cli.progress import ProgressTracker
from src.stockinfo_dl.domain import atomic_io
from src.stockinfo_dl.feedback import observation_contract as fb
from src.stockinfo_dl.feedback.issue_ledger import IssueLedger


def _patch_flaky_replace(monkeypatch, *, winerror: int, fail_count: int):
    """Simulate transient Windows sharing/lock errors on os.replace."""
    real_replace = os.replace
    attempts = 0
    delays: list[float] = []

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts <= fail_count:
            err = PermissionError(f"transient winerror={winerror}")
            setattr(err, "winerror", winerror)
            raise err
        real_replace(source, destination)

    monkeypatch.setattr(atomic_io.os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_io, "sleep", delays.append)
    return lambda: (attempts, list(delays))


def _spy_fsync(monkeypatch) -> list[int]:
    fds: list[int] = []
    real_fsync = os.fsync

    def record_fsync(fd: int) -> None:
        fds.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", record_fsync)
    return fds


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_atomic_bytes_fsyncs_and_retries_winerror(tmp_path, monkeypatch, winerror):
    target = tmp_path / "blob.bin"
    target.write_bytes(b"old-bytes")
    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=winerror, fail_count=2)

    with atomic_io.atomic_bytes(target) as stream:
        stream.write(b"new-bytes")

    attempts, delays = stats()
    assert attempts == 3
    assert len(delays) == 2
    assert len(fsyncs) == 1
    assert target.read_bytes() == b"new-bytes"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_json_storage_save_atomic_fsync_and_winerror_retry(tmp_path, monkeypatch, winerror):
    target = tmp_path / "mapping.json"
    storage = JsonStorage(str(target))
    assert storage.save({"000001": {"orgId": "old"}}) is True

    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=winerror, fail_count=1)
    assert storage.save({"000001": {"orgId": "new"}}) is True

    attempts, delays = stats()
    assert attempts == 2
    assert len(delays) == 1
    assert len(fsyncs) == 1
    assert storage.load() == {"000001": {"orgId": "new"}}
    assert list(tmp_path.iterdir()) == [target]


def test_json_storage_save_preserves_existing_file_on_permanent_replace_failure(tmp_path, monkeypatch):
    target = tmp_path / "mapping.json"
    storage = JsonStorage(str(target))
    assert storage.save({"000001": {"orgId": "original"}}) is True

    _patch_flaky_replace(monkeypatch, winerror=33, fail_count=10)
    assert storage.save({"000001": {"orgId": "broken"}}) is False
    assert storage.load() == {"000001": {"orgId": "original"}}
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_progress_tracker_save_atomic_fsync_and_winerror_retry(tmp_path, monkeypatch, winerror):
    target = tmp_path / "progress.json"
    tracker = ProgressTracker(log_file=str(target))
    tracker.init_run("companies.txt", 2)

    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=winerror, fail_count=1)
    tracker.mark_completed("000001")

    attempts, delays = stats()
    assert attempts == 2
    assert len(delays) == 1
    assert len(fsyncs) == 1
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["completed"] == ["000001"]
    assert list(tmp_path.iterdir()) == [target]


def test_progress_tracker_preserves_existing_file_on_permanent_replace_failure(tmp_path, monkeypatch):
    target = tmp_path / "progress.json"
    tracker = ProgressTracker(log_file=str(target))
    tracker.init_run("companies.txt", 2)
    before = target.read_text(encoding="utf-8")

    _patch_flaky_replace(monkeypatch, winerror=32, fail_count=10)
    with pytest.raises(PermissionError):
        tracker.mark_completed("000002")

    assert target.read_text(encoding="utf-8") == before
    assert list(tmp_path.iterdir()) == [target]


def _deviation_obs(run_id: str, issue_key: str) -> dict[str, str]:
    return fb.make_observation(
        run_id=run_id,
        attempt_id="try-1",
        step_id="step-1",
        check_id=fb.CHECK_CANDIDATE_IDENTITY,
        expected="verified",
        actual="missing",
        disposition="deviation",
        issue_key=issue_key,
        evidence_ref="case-atomic",
        version="2.0.0",
    )


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_issue_ledger_record_atomic_fsync_and_winerror_retry(tmp_path, monkeypatch, winerror):
    ledger_dir = tmp_path / "issues"
    ledger = IssueLedger(ledger_dir)
    assert ledger.record(_deviation_obs("run-1", "atomic-issue")) is True

    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=winerror, fail_count=1)
    assert ledger.record(_deviation_obs("run-2", "atomic-issue")) is True

    attempts, delays = stats()
    assert attempts == 2
    assert len(delays) == 1
    assert len(fsyncs) == 1
    cards = ledger.cards()
    assert len(cards) == 1
    assert [row["run_id"] for row in cards[0]["runs"]] == ["run-1", "run-2"]
    assert [p.name for p in ledger_dir.iterdir()] == ["atomic-issue.json"]


def test_issue_ledger_preserves_existing_card_on_permanent_replace_failure(tmp_path, monkeypatch):
    ledger_dir = tmp_path / "issues"
    ledger = IssueLedger(ledger_dir)
    assert ledger.record(_deviation_obs("run-1", "atomic-issue")) is True
    card_path = ledger_dir / "atomic-issue.json"
    before = card_path.read_text(encoding="utf-8")

    _patch_flaky_replace(monkeypatch, winerror=5, fail_count=10)
    with pytest.raises(PermissionError):
        ledger.record(_deviation_obs("run-2", "atomic-issue"))

    assert card_path.read_text(encoding="utf-8") == before
    assert [p.name for p in ledger_dir.iterdir()] == ["atomic-issue.json"]


def test_cninfo_http_fetch_pdf_fsyncs_before_atomic_replace(tmp_path, monkeypatch):
    pdf = b"%PDF-" + b"z" * 256
    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=33, fail_count=1)
    monkeypatch.setattr("src.stockinfo_dl.adapters.cninfo_http.TRANSPORT_HOSTS", {"127.0.0.1"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(pdf)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(pdf)
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            self.close_connection = True

        def log_message(self, _format, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/report.pdf"
            fetched = CninfoAnnouncementClient().fetch_pdf(url, tmp_path)
        finally:
            server.shutdown()
            thread.join()

    attempts, delays = stats()
    assert len(fsyncs) == 1
    assert attempts == 2
    assert len(delays) == 1
    assert fetched.path == tmp_path / "report.pdf"
    assert fetched.path.read_bytes() == pdf
    assert list(tmp_path.iterdir()) == [fetched.path]
