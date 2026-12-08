from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import socket
import sys
import threading
import urllib.request

import pytest

from src.stockinfo_dl.ports.acquisition_budget import ProviderAcquisitionBudget
from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError
from src.stockinfo_dl.feedback import feedback_files

pytestmark = pytest.mark.regression


_PDF = b"%PDF-" + b"x" * 495


@contextmanager
def _pdf_server(body: bytes, declared: int | None, content_type: str = "application/pdf"):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            if declared is not None:
                self.send_header("Content-Length", str(declared))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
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
            yield f"http://127.0.0.1:{server.server_port}/report.pdf"
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(autouse=True)
def loopback_transport(monkeypatch):
    monkeypatch.setattr("src.stockinfo_dl.adapters.cninfo_http.TRANSPORT_HOSTS", {"127.0.0.1"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)


@pytest.mark.parametrize("budgeted", [False, True])
def test_truncated_length_preserves_existing_pdf(tmp_path, budgeted):
    budget = ProviderAcquisitionBudget(10_000, 5, "0") if budgeted else None
    existing = tmp_path / "report.pdf"
    existing.write_bytes(_PDF + b"old")
    with _pdf_server(_PDF, 10_000) as url:
        with pytest.raises(CninfoApiError) as exc_info:
            CninfoAnnouncementClient().fetch_pdf(url, tmp_path, budget=budget)

    assert exc_info.value.error_code == "upstream_unavailable"
    assert exc_info.value.retryable
    assert existing.read_bytes() == _PDF + b"old"
    assert list(tmp_path.iterdir()) == [existing]
    if budget is not None:
        assert budget.response_bytes_used == len(_PDF)


@pytest.mark.parametrize("budgeted", [False, True])
@pytest.mark.parametrize("declared", [None, len(_PDF)])
def test_complete_pdf_replaces_existing_file(tmp_path, budgeted, declared):
    initial = tmp_path / "report.pdf"
    initial.write_bytes(_PDF + b"old")
    budget = ProviderAcquisitionBudget(len(_PDF) + (declared is None), 5, "0") if budgeted else None

    with _pdf_server(_PDF, declared) as url:
        output = CninfoAnnouncementClient().fetch_pdf(url, tmp_path, budget=budget)

    assert output.path == initial
    assert output.path.read_bytes() == _PDF
    # SID-G01: the delivered identity is measured while streaming, not later.
    assert output.byte_size == len(_PDF)
    assert output.sha256 == hashlib.sha256(_PDF).hexdigest()
    assert list(tmp_path.iterdir()) == [output.path]
    if budget is not None:
        assert budget.response_bytes_used == len(_PDF)


def test_download_streams_hash_and_magic_in_one_pass(tmp_path, monkeypatch):
    """SID-G01: one streaming pass owns byte size, SHA-256 and the PDF magic."""
    import src.stockinfo_dl.adapters.cninfo_http as cninfo_http

    digest_calls: list[bytes] = []
    real_sha256 = hashlib.sha256

    def counting_sha256(*args, **kwargs):
        digest_calls.append(b"*")
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(cninfo_http.hashlib, "sha256", counting_sha256)

    opened: list[Path] = []
    real_open = Path.open

    def spy_open(self, *args, **kwargs):
        opened.append(Path(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_open)

    with _pdf_server(_PDF, len(_PDF)) as url:
        fetched = CninfoAnnouncementClient().fetch_pdf(url, tmp_path)
        opened_during_download = list(opened)

    assert len(digest_calls) == 1, "exactly one streaming SHA-256 pass"
    assert fetched.sha256 == real_sha256(_PDF).hexdigest()
    assert fetched.byte_size == len(_PDF)
    assert fetched.path not in opened_during_download, "no re-open of the staged file"


def _candidate(transport_url: str):
    from src.stockinfo_dl.domain.disclosure_contract import DisclosureCandidate

    return DisclosureCandidate(
        candidate_id="cninfo:1001",
        provider="cninfo",
        provider_document_id="1001",
        identity_method="announcement_id",
        market="CN",
        entity="600000",
        title="示例公司2024年年度报告",
        source_url="https://www.cninfo.com.cn/new/disclosure/detail?announcementId=1001",
        document_kind="annual_report",
        form_type="annual_report",
        filing_date="2025-03-25",
        fiscal_year=2024,
        fiscal_period="FY",
        language="zh-CN",
        amended=False,
        transport_url=transport_url,
    )


def test_adapter_fetch_reuses_transport_facts_without_reopening(tmp_path, monkeypatch):
    """SID-G01: the adapter must not re-open the file it just staged."""
    from src.stockinfo_dl.adapters.company_wiki_adapter import StockInfoCompanyWikiAdapter

    opened: list[Path] = []
    real_open = Path.open

    def spy_open(self, *args, **kwargs):
        opened.append(Path(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_open)

    staging = tmp_path / "staging"
    with _pdf_server(_PDF, len(_PDF)) as url:
        receipt = StockInfoCompanyWikiAdapter().fetch(_candidate(url), staging)
        opened_during_fetch = list(opened)

    staged = Path(receipt.staged_path)
    assert staged not in opened_during_fetch, "adapter re-read the staged bytes"
    assert receipt.byte_size == len(_PDF)
    assert receipt.content_sha256 == hashlib.sha256(_PDF).hexdigest()
    assert staged.read_bytes() == _PDF


def test_waf_html_disguised_as_pdf_is_still_rejected(tmp_path):
    """KEEP SID-G12: the challenge page must not pass as a PDF."""
    html = b"<!DOCTYPE html><html><body>challenge</body></html>" + b"x" * 512
    with _pdf_server(html, len(html)) as url:
        with pytest.raises(CninfoApiError) as exc_info:
            CninfoAnnouncementClient().fetch_pdf(url, tmp_path)

    assert exc_info.value.error_code == "pdf_magic_invalid"
    assert not exc_info.value.retryable
    assert list(tmp_path.iterdir()) == []


def test_replace_failure_preserves_existing_pdf(tmp_path, monkeypatch):
    existing = tmp_path / "report.pdf"
    existing.write_bytes(_PDF + b"old")

    def fail(_source, destination):
        assert Path(destination).read_bytes() == _PDF + b"old"
        raise PermissionError("permanent failure")

    monkeypatch.setattr(feedback_files.os, "replace", fail)
    with _pdf_server(_PDF, len(_PDF)) as url:
        with pytest.raises(PermissionError, match="permanent failure"):
            CninfoAnnouncementClient().fetch_pdf(url, tmp_path)
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == _PDF + b"old"


@pytest.mark.parametrize("winerror", [5, 32, 33])
@pytest.mark.parametrize("recover", [True, False])
def test_feedback_publish_retries_windows_sharing_errors(tmp_path, monkeypatch, winerror, recover):
    target = tmp_path / "status.json"
    target.write_text("old", encoding="utf-8")
    real_replace = feedback_files.os.replace
    attempts = 0

    def replace(source, destination):
        nonlocal attempts
        attempts += 1
        assert Path(destination).read_text(encoding="utf-8") == "old"
        if attempts == 1 or not recover:
            error = PermissionError("temporary sharing violation")
            error.winerror = winerror
            raise error
        real_replace(source, destination)

    def publish():
        with feedback_files.atomic_text(target) as stream:
            stream.write("new")

    monkeypatch.setattr(feedback_files.os, "replace", replace)
    if recover:
        publish()
        assert attempts == 2
        assert target.read_text(encoding="utf-8") == "new"
    else:
        with pytest.raises(PermissionError, match="temporary sharing violation"):
            publish()
        assert 2 <= attempts <= 5
        assert target.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="native Windows share mode")
def test_feedback_publish_retries_a_real_open_windows_file(tmp_path, monkeypatch):
    target = tmp_path / "status.json"
    target.write_text("old", encoding="utf-8")
    retry_delays = []

    with target.open("rb") as reader:
        def release_reader(delay):
            retry_delays.append(delay)
            assert reader.read() == b"old"
            reader.close()

        monkeypatch.setattr(feedback_files, "sleep", release_reader)
        with feedback_files.atomic_text(target) as stream:
            stream.write("new")

    assert len(retry_delays) == 1
    assert target.read_text(encoding="utf-8") == "new"
    assert list(tmp_path.iterdir()) == [target]
