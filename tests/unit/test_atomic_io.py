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


def _patch_flaky_replace(
    monkeypatch,
    *,
    winerror: int | None,
    fail_count: int,
    error_cls: type[OSError] = PermissionError,
    events: list[str] | None = None,
):
    """Simulate transient or non-retryable errors on os.replace."""
    real_replace = os.replace
    attempts = 0
    delays: list[float] = []

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if events is not None:
            events.append("replace")
        if attempts <= fail_count:
            err = error_cls(f"replace error winerror={winerror}")
            if winerror is not None:
                setattr(err, "winerror", winerror)
            raise err
        real_replace(source, destination)

    monkeypatch.setattr(atomic_io.os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_io, "sleep", delays.append)
    return lambda: (attempts, list(delays))


def _spy_fsync(monkeypatch, *, events: list[str] | None = None) -> list[int]:
    fds: list[int] = []
    real_fsync = os.fsync

    def record_fsync(fd: int) -> None:
        fds.append(fd)
        if events is not None:
            events.append("fsync")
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


@pytest.mark.parametrize(
    ("error_cls", "winerror"),
    [
        (PermissionError, None),
        (OSError, 2),
        (OSError, 183),
    ],
)
def test_replace_file_does_not_retry_non_retryable_errors(
    tmp_path, monkeypatch, error_cls, winerror
):
    source = tmp_path / "source.tmp"
    target = tmp_path / "target.txt"
    source.write_text("new-content", encoding="utf-8")
    target.write_text("original-content", encoding="utf-8")
    stats = _patch_flaky_replace(
        monkeypatch, winerror=winerror, fail_count=10, error_cls=error_cls
    )

    with pytest.raises(error_cls):
        atomic_io.replace_file(source, target)

    attempts, delays = stats()
    assert attempts == 1
    assert delays == []
    assert target.read_text(encoding="utf-8") == "original-content"
    assert source.read_text(encoding="utf-8") == "new-content"


@pytest.mark.parametrize(
    ("error_cls", "winerror"),
    [
        (PermissionError, None),
        (OSError, 2),
        (OSError, 183),
    ],
)
def test_atomic_text_does_not_retry_non_retryable_errors(
    tmp_path, monkeypatch, error_cls, winerror
):
    target = tmp_path / "note.txt"
    target.write_text("original-text", encoding="utf-8")
    stats = _patch_flaky_replace(
        monkeypatch, winerror=winerror, fail_count=10, error_cls=error_cls
    )

    with pytest.raises(error_cls):
        with atomic_io.atomic_text(target) as stream:
            stream.write("replacement-text")

    attempts, delays = stats()
    assert attempts == 1
    assert delays == []
    assert target.read_text(encoding="utf-8") == "original-text"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    ("error_cls", "winerror"),
    [
        (PermissionError, None),
        (OSError, 2),
        (OSError, 183),
    ],
)
def test_atomic_bytes_does_not_retry_non_retryable_errors(
    tmp_path, monkeypatch, error_cls, winerror
):
    target = tmp_path / "blob.bin"
    target.write_bytes(b"original-bytes")
    stats = _patch_flaky_replace(
        monkeypatch, winerror=winerror, fail_count=10, error_cls=error_cls
    )

    with pytest.raises(error_cls):
        with atomic_io.atomic_bytes(target) as stream:
            stream.write(b"replacement-bytes")

    attempts, delays = stats()
    assert attempts == 1
    assert delays == []
    assert target.read_bytes() == b"original-bytes"
    assert list(tmp_path.iterdir()) == [target]


def test_atomic_text_mid_write_exception_cleans_temp_without_fsync_or_replace(
    tmp_path, monkeypatch
):
    target = tmp_path / "note.txt"
    target.write_text("existing-text", encoding="utf-8")
    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=None, fail_count=0)

    with pytest.raises(RuntimeError, match="mid-write text boom"):
        with atomic_io.atomic_text(target) as stream:
            stream.write("partial-text")
            raise RuntimeError("mid-write text boom")

    attempts, delays = stats()
    assert fsyncs == []
    assert attempts == 0
    assert delays == []
    assert target.read_text(encoding="utf-8") == "existing-text"
    assert list(tmp_path.iterdir()) == [target]


def test_atomic_bytes_mid_write_exception_cleans_temp_without_fsync_or_replace(
    tmp_path, monkeypatch
):
    target = tmp_path / "blob.bin"
    target.write_bytes(b"existing-bytes")
    fsyncs = _spy_fsync(monkeypatch)
    stats = _patch_flaky_replace(monkeypatch, winerror=None, fail_count=0)

    with pytest.raises(RuntimeError, match="mid-write bytes boom"):
        with atomic_io.atomic_bytes(target) as stream:
            stream.write(b"partial-bytes")
            raise RuntimeError("mid-write bytes boom")

    attempts, delays = stats()
    assert fsyncs == []
    assert attempts == 0
    assert delays == []
    assert target.read_bytes() == b"existing-bytes"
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

    stats = _patch_flaky_replace(monkeypatch, winerror=33, fail_count=10)
    assert storage.save({"000001": {"orgId": "broken"}}) is False
    attempts, delays = stats()
    assert attempts == 4
    assert len(delays) == 3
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

    stats = _patch_flaky_replace(monkeypatch, winerror=32, fail_count=10)
    with pytest.raises(PermissionError):
        tracker.mark_completed("000002")

    attempts, delays = stats()
    assert attempts == 4
    assert len(delays) == 3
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

    stats = _patch_flaky_replace(monkeypatch, winerror=5, fail_count=10)
    with pytest.raises(PermissionError):
        ledger.record(_deviation_obs("run-2", "atomic-issue"))

    attempts, delays = stats()
    assert attempts == 4
    assert len(delays) == 3
    assert card_path.read_text(encoding="utf-8") == before
    assert [p.name for p in ledger_dir.iterdir()] == ["atomic-issue.json"]


def test_cninfo_http_fetch_pdf_fsyncs_before_atomic_replace(tmp_path, monkeypatch):
    pdf = b"%PDF-" + b"z" * 256
    events: list[str] = []
    fsyncs = _spy_fsync(monkeypatch, events=events)
    stats = _patch_flaky_replace(monkeypatch, winerror=33, fail_count=1, events=events)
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
    assert events == ["fsync", "replace", "replace"]
    assert events.index("fsync") < events.index("replace")
    assert fetched.path == tmp_path / "report.pdf"
    assert fetched.path.read_bytes() == pdf
    assert list(tmp_path.iterdir()) == [fetched.path]
