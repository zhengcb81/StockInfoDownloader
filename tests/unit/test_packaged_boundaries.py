"""Published SID compatibility and dependency boundaries, without provider traffic."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import sys
from threading import Thread
from urllib.parse import parse_qs

import pytest
from src.cninfo_api import CninfoAnnouncementClient
from src.config import load_config
from src.exceptions import ConfigError
from src.orgid import OrgIdCrawler


def test_wire_models_import_without_transports_or_application(tmp_path):
    script = """
from importlib.abc import MetaPathFinder
import sys

class NoApplication(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        forbidden = ('requests', 'playwright', 'stockinfo_dl.adapters',
                     'stockinfo_dl.feedback', 'stockinfo_dl.observability', 'stockinfo_dl.cli')
        if any(fullname == name or fullname.startswith(name + '.') for name in forbidden):
            raise AssertionError(fullname)

sys.meta_path.insert(0, NoApplication())
from stockinfo_dl.domain.models import DownloadRequest
from stockinfo_dl.domain.report_metadata import report_metadata
assert DownloadRequest(stock_code='600001', stock_name='Fixture').stock_code == '600001'
assert report_metadata('2025年年度报告')[:2] == ('annual_report', 2025)
"""
    result = subprocess.run([sys.executable, "-B", "-I", "-c", script], cwd=tmp_path,
                            capture_output=True, timeout=15,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")


def test_browser_compatible_orgid_uses_same_http_owner(tmp_path):
    observed = []
    code = "600001"

    class BrowserMustNotRun:
        def navigate(self, url):
            pytest.fail("HTTP identified this issuer; browser fallback must not start")

    class Announcements(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            request = self.rfile.read(int(self.headers["Content-Length"]))
            observed.append((self.path, parse_qs(request.decode("utf8"))))
            body = json.dumps({"totalRecordNum": 2, "hasMore": False, "announcements": [
                {"secCode": "600002", "orgId": "another-org"},
                {"secCode": code, "orgId": "fixture-org"},
            ]}).encode("utf8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Announcements) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}/announcements"
            client = CninfoAnnouncementClient(announcement_endpoint=endpoint)
            crawler = OrgIdCrawler(client=client, browser_strategy=BrowserMustNotRun())
            assert crawler.get_org_id(code) == "fixture-org"
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert len(observed) == 1
    path, form = observed[0]
    assert path == "/announcements"
    assert form["stock"] == [code + ","]
    assert form["column"] == ["sse"]


def test_only_an_implicitly_missing_config_can_use_defaults(tmp_path):
    config = tmp_path / "nonexistent.json"
    assert load_config(str(config))["download"]["max_pages"] > 0
    with pytest.raises(ConfigError, match="not found"):
        load_config(str(config), required=True)

@pytest.mark.parametrize(
    "title, kind, year, period",
    [
        ("1998 年年度报告", "annual_report", 1998, "FY"),
        ("2026年第二季度报告", "quarterly_report", 2026, "Q2"),
        ("2026年第三季度报告", "quarterly_report", 2026, "Q3"),
        ("2026年季度报告", "quarterly_report", 2026, "UNKNOWN"),
    ],
)
def test_report_classification_does_not_invent_a_fiscal_quarter(title, kind, year, period):
    from stockinfo_dl.domain.report_metadata import report_metadata

    actual_kind, actual_year, _form, actual_period, _amended = report_metadata(title)
    assert (actual_kind, actual_year, actual_period) == (kind, year, period)

def test_adapter_page_limit_uses_loaded_settings(tmp_path):
    from stockinfo_dl.cli.adapter_input import decode_discovery
    from stockinfo_dl.cli.config import load_config as installed_config

    config_file = tmp_path / "settings.json"
    config_file.write_text('{"download":{"max_pages":2}}', encoding="utf-8")
    config = installed_config(str(config_file), required=True)
    request = decode_discovery({
        "entity": "Synthetic", "security_id": "600001",
        "document_kind": "annual_report", "fiscal_year": 2025,
    }, default_max_pages=config["download"]["max_pages"])
    assert request.max_pages == 2
