"""Shared real-transport harness for the P5-09 seven-dimension offline E2E.

Every case in ``tests/e2e/test_p5_d*`` drives the shipped JSON CLI as a real
operating-system subprocess:

* the child receives ``tests/fixtures/p5_offline`` first on ``PYTHONPATH``, so
  its ``sitecustomize`` maps only the two official CNINFO hosts onto this
  module's loopback ``ThreadingHTTPServer`` and refuses every other destination;
* the announcement JSON API, the org-id query, the public stock directory and
  the streamed PDF transport are all served by that real HTTP server bound to
  ``127.0.0.1:0``;
* configuration is read from a real JSON file by the production loader, and all
  writable state (staging, logs, feedback root) lives under the case's
  ``tmp_path``.

Nothing is patched in-process: no ``monkeypatch``, no ``runpy``, no fake
transport object.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

from tests.native_process_fixture import native_run, native_start

WORKTREE = Path(__file__).resolve().parents[2]
BOOTSTRAP = WORKTREE / "tests" / "fixtures" / "p5_offline"

SEC = "600000"
ORG = "gshk0001211"
NAME = "示例公司"
DOCUMENT_ID = "900001001"
ANNOUNCEMENT_TITLE = "600000 2024年年度报告"
PDF_PATH = f"/finalpage/2025-03-20/{DOCUMENT_ID}.PDF"
TRANSPORT_URL = f"https://static.cninfo.com.cn{PDF_PATH}"
SOURCE_URL = (
    "https://www.cninfo.com.cn/new/disclosure/detail"
    f"?stockCode={SEC}&announcementId={DOCUMENT_ID}"
    "&announcementTime=2025-03-20%2010:00"
)
FILING_DATE = "2025-03-20"

# Comfortably above the production ``MIN_FILE_SIZE`` (100 bytes).
PDF_BYTES = b"%PDF-1.7\n" + b"p5-sid-offline-transport-" * 40 + b"\n%%EOF\n"
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()
NON_PDF_BYTES = b"<!DOCTYPE html><html><body>" + b"not a pdf " * 40 + b"</body></html>"
HTML_CHALLENGE = b"<html><head><title>challenge</title></head><body>verify</body></html>"

BUDGET: dict[str, Any] = {
    "schema_version": "1.0",
    "max_response_bytes": 1_048_576,
    "timeout_seconds": 30,
    "max_cost_usd": "0",
}

_ANNOUNCEMENT_MS = int(
    # 2025-03-20 10:00 China disclosure time (UTC+08:00).
    datetime(2025, 3, 20, 2, 0, tzinfo=timezone.utc).timestamp() * 1000
)


# ---------------------------------------------------------------------------
# fixture payloads
# ---------------------------------------------------------------------------


def announcement_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "announcementId": DOCUMENT_ID,
        "announcementTime": _ANNOUNCEMENT_MS,
        "announcementTitle": ANNOUNCEMENT_TITLE,
        "secCode": SEC,
        "secName": NAME,
        "orgId": ORG,
        "adjunctType": "PDF",
        "adjunctUrl": PDF_PATH.lstrip("/"),
    }
    row.update(overrides)
    return row


def page_payload(*, rows: list[dict[str, Any]] | None = None, total: int | None = None,
                 totalpages: int = 1, has_more: bool = False) -> dict[str, Any]:
    records = [announcement_row()] if rows is None else rows
    return {
        "totalRecordNum": len(records) if total is None else total,
        "announcements": records,
        "totalpages": totalpages,
        "hasMore": has_more,
    }


def identity_payload(**overrides: Any) -> dict[str, Any]:
    """One identity query answer: the official record for ``SEC`` + ``ORG``."""
    row = {
        "announcementId": DOCUMENT_ID,
        "announcementTime": _ANNOUNCEMENT_MS,
        "announcementTitle": ANNOUNCEMENT_TITLE,
        "secCode": SEC,
        "secName": NAME,
        "orgId": ORG,
        "adjunctType": "PDF",
        "adjunctUrl": PDF_PATH.lstrip("/"),
    }
    row.update(overrides)
    return {
        "totalRecordNum": 1,
        "announcements": [row],
        "totalpages": 1,
        "hasMore": False,
    }


def discovery_payload(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "entity": NAME,
        "market": "CN",
        "security_id": SEC,
        "document_kind": "annual_report",
        "fiscal_year": 2024,
        "org_id": ORG,
        "acquisition_budget": dict(BUDGET),
    }
    value.update(overrides)
    return value


def candidate_payload(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "candidate_id": f"cninfo:{DOCUMENT_ID}",
        "provider": "cninfo",
        "provider_document_id": DOCUMENT_ID,
        "identity_method": "announcement_id",
        "market": "CN",
        "entity": SEC,
        "title": ANNOUNCEMENT_TITLE,
        "source_url": SOURCE_URL,
        "document_kind": "annual_report",
        "form_type": "annual_report",
        "filing_date": FILING_DATE,
        "fiscal_year": 2024,
        "fiscal_period": "FY",
        "language": "zh-CN",
        "amended": False,
        "transport_url": TRANSPORT_URL,
        "security_id": SEC,
    }
    value.update(overrides)
    return value


def fetch_payload(
    candidate_overrides: dict[str, Any] | None = None,
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    candidate = candidate_payload(**(candidate_overrides or {}))
    payload: dict[str, Any] = {
        **candidate,
        "adapter_payload_json": json.dumps(candidate, ensure_ascii=False),
        "acquisition_budget": dict(BUDGET),
    }
    if extra:
        payload.update(extra)
    return payload


# ---------------------------------------------------------------------------
# loopback CNINFO stand-in
# ---------------------------------------------------------------------------


class Loopback:
    """Real ``ThreadingHTTPServer`` standing in for the CNINFO endpoints.

    ``pages``          ``pageNum`` -> announcement page JSON
    ``identity``       answer for the identity query (``searchkey`` present)
    ``page_body``      raw body override (malformed JSON, torn body, ...)
    ``pdf_mode``       ``ok`` | ``hold`` | ``truncated_declared`` |
                       ``headers_then_drop`` | ``html_challenge`` | ``non_pdf`` |
                       ``http_500`` | ``not_found``
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.bytes_sent = 0
        self.pages: dict[str, dict[str, Any]] = {}
        self.identity: dict[str, Any] | None = None
        self.page_body: bytes | None = None
        self.page_status = 200
        self.pdf_mode = "ok"
        self.pdf_body = PDF_BYTES
        self.pdf_hold_seconds = 30.0
        self.pdf_started = threading.Event()
        self.pdf_release = threading.Event()
        self.pdf_served = threading.Event()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(
            target=self.server.serve_forever, name="p5-loopback", daemon=True
        )

    # -- lifecycle ---------------------------------------------------------
    @property
    def base(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "Loopback":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.pdf_release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    # -- observations ------------------------------------------------------
    def record(self, method: str, path: str, form: dict[str, str]) -> None:
        with self._lock:
            self.requests.append({"method": method, "path": path, "form": form})

    def _count(self, size: int) -> None:
        with self._lock:
            self.bytes_sent += size

    def _snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.requests)

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()

    @property
    def total_requests(self) -> int:
        return len(self._snapshot())

    @property
    def announcement_posts(self) -> list[dict[str, Any]]:
        return [
            item for item in self._snapshot()
            if item["method"] == "POST" and "searchkey" not in item["form"]
        ]

    @property
    def identity_posts(self) -> list[dict[str, Any]]:
        return [
            item for item in self._snapshot()
            if item["method"] == "POST" and "searchkey" in item["form"]
        ]

    @property
    def pdf_gets(self) -> list[dict[str, Any]]:
        return [item for item in self._snapshot() if item["method"] == "GET"]

    def pdf_gets_for(self, path: str) -> int:
        return sum(1 for item in self.pdf_gets if item["path"] == path)

    # -- HTTP handler ------------------------------------------------------
    def _send(self, handler: BaseHTTPRequestHandler, code: int, body: bytes,
              content_type: str) -> None:
        try:
            handler.send_response(code)
            handler.send_header("Content-Type", content_type)
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # The client is gone (killed child): the request was still observed.
            return
        self._count(len(body))

    def _handler(self):
        state = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 - stdlib naming
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                form = {
                    key: values[0]
                    for key, values in parse_qs(
                        raw.decode("utf-8", "replace"), keep_blank_values=True
                    ).items()
                }
                state.record("POST", self.path, form)
                if "searchkey" in form:
                    if state.identity is None:
                        state._send(self, 404, b'{"error":"no identity"}', "application/json")
                        return
                    state._send(
                        self, 200,
                        json.dumps(state.identity, ensure_ascii=False).encode("utf-8"),
                        "application/json;charset=UTF-8",
                    )
                    return
                if state.page_body is not None:
                    state._send(
                        self, state.page_status, state.page_body,
                        "application/json;charset=UTF-8",
                    )
                    return
                payload = state.pages.get(form.get("pageNum", "1"))
                if payload is None:
                    payload = page_payload(rows=[], total=0)
                state._send(
                    self, 200,
                    json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    "application/json;charset=UTF-8",
                )

            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                state.record("GET", self.path, {})
                mode = state.pdf_mode
                if mode == "not_found":
                    state._send(self, 404, b"not found", "text/plain")
                    return
                if mode == "http_500":
                    state._send(self, 500, b"upstream failure", "text/plain")
                    return
                if mode == "html_challenge":
                    state._send(self, 200, HTML_CHALLENGE, "text/html;charset=utf-8")
                    return
                if mode == "non_pdf":
                    state._send(self, 200, NON_PDF_BYTES, "application/pdf")
                    return
                if mode == "truncated_declared":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Length", "10000")
                    self.end_headers()
                    self.wfile.write(state.pdf_body[:500])
                    self.wfile.flush()
                    state._count(500)
                    self.close_connection = True
                    state.pdf_served.set()
                    return
                if mode == "headers_then_drop":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Length", "10000")
                    self.end_headers()
                    self.wfile.flush()
                    self.close_connection = True
                    state.pdf_served.set()
                    return
                body = state.pdf_body
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if mode == "hold":
                        half = max(1, len(body) // 2)
                        self.wfile.write(body[:half])
                        self.wfile.flush()
                        state.pdf_started.set()
                        state.pdf_release.wait(state.pdf_hold_seconds)
                        self.wfile.write(body[half:])
                    else:
                        self.wfile.write(body)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    state.pdf_served.set()
                    return
                state._count(len(body))
                state.pdf_served.set()

        return Handler


# ---------------------------------------------------------------------------
# child command line
# ---------------------------------------------------------------------------


def cli_env(root: Path, base_url: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "RESEARCH_FEEDBACK_OUT",
        "RESEARCH_FEEDBACK_RUN_ID",
        "RESEARCH_FEEDBACK_ATTEMPT_ID",
        "RESEARCH_FEEDBACK_DIR",
    ):
        env.pop(name, None)
    env.update(
        {
            "PYTHONPATH": os.pathsep.join((str(BOOTSTRAP), str(WORKTREE))),
            "P5_LOOPBACK": base_url,
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "RESEARCH_FEEDBACK_STATE_ROOT": str(Path(root) / "feedback-state"),
            "SID_DIAGNOSTIC_LOG_DIR": str(Path(root) / "diagnostics"),
            "SID_DIAGNOSTIC_FALLBACK_DIR": str(Path(root) / "diagnostics-fallback"),
        }
    )
    if extra:
        env.update(extra)
    return env


def cli_command(action: str, config: Path, extra_args: tuple[str, ...] = ()) -> list[str]:
    return [
        sys.executable,
        "-B",
        "-m",
        "src.company_wiki_adapter_cli",
        action,
        "--config",
        str(config),
        *extra_args,
    ]


def run_cli(
    root: Path,
    *,
    config: Path,
    loopback: Loopback,
    payload: dict[str, Any] | None = None,
    action: str = "discover",
    extra_args: tuple[str, ...] = (),
    env_extra: dict[str, str] | None = None,
    stdin_text: str | None = None,
    timeout: float = 180.0,
) -> subprocess.CompletedProcess:
    text = stdin_text if stdin_text is not None else json.dumps(payload, ensure_ascii=False)
    return native_run(
        cli_command(action, config, extra_args),
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(root),
        env=cli_env(root, loopback.base, env_extra),
        timeout=timeout,
        check=False,
    )


def start_cli(
    root: Path,
    *,
    config: Path,
    loopback: Loopback,
    payload: dict[str, Any] | None = None,
    action: str = "discover",
    extra_args: tuple[str, ...] = (),
    env_extra: dict[str, str] | None = None,
) -> subprocess.Popen:
    proc = native_start(
        cli_command(action, config, extra_args),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(root),
        env=cli_env(root, loopback.base, env_extra),
        start_new_session=(os.name != "nt"),
    )
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload or {}, ensure_ascii=False))
    proc.stdin.close()
    return proc


def collect(proc: subprocess.Popen) -> tuple[str, str]:
    """Read a started child's pipes after it has been reaped."""
    out = proc.stdout.read() if proc.stdout is not None else ""
    err = proc.stderr.read() if proc.stderr is not None else ""
    proc.wait(timeout=30)
    return out, err


# ---------------------------------------------------------------------------
# process-tree facts (D3 kill safety)
# ---------------------------------------------------------------------------


_CONSOLE_HOSTS = frozenset({"conhost.exe", "openconsole.exe", "conhost"})


def _win32_process_table() -> dict[int, list[tuple[int, str]]]:
    """``parent_pid -> [(child_pid, exe_name)]`` from a real Toolhelp32 snapshot."""
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE or not snapshot:
        return {}
    table: dict[int, list[tuple[int, str]]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(ctypes.c_void_p(snapshot), ctypes.byref(entry)):
            return {}
        while True:
            table.setdefault(int(entry.th32ParentProcessID), []).append(
                (int(entry.th32ProcessID), str(entry.szExeFile))
            )
            if not kernel32.Process32NextW(ctypes.c_void_p(snapshot), ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(snapshot))
    return table


def _posix_process_table() -> dict[int, list[tuple[int, str]]]:
    table: dict[int, list[tuple[int, str]]] = {}
    proc = Path("/proc")
    if not proc.is_dir():
        return table
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        try:
            name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            name = ""
        try:
            table.setdefault(int(fields[1]), []).append((int(entry.name), name.lower()))
        except (IndexError, ValueError):
            continue
    return table


def descendant_processes(root_pid: int) -> dict[int, str]:
    """Every live descendant of ``root_pid`` as ``pid -> executable name``."""
    table = _win32_process_table() if os.name == "nt" else _posix_process_table()
    found: dict[int, str] = {}
    frontier = [root_pid]
    while frontier:
        current = frontier.pop()
        for child, name in table.get(current, ()):
            if child not in found:
                found[child] = name
                frontier.append(child)
    return found


def descendant_pids(root_pid: int, *, include_console_hosts: bool = False) -> set[int]:
    """Live descendants, excluding the Windows console host the OS attaches.

    A ``CREATE_NO_WINDOW`` console child still has a hidden ``conhost.exe``
    attached by the operating system; that host is not a process the CLI
    spawned, so it is filtered unless explicitly requested.
    """
    processes = descendant_processes(root_pid)
    if include_console_hosts:
        return set(processes)
    return {pid for pid, name in processes.items() if name.lower() not in _CONSOLE_HOSTS}


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        try:
            state = stat.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return True
        return state != "Z"
    return True


def terminate_tree(pid: int) -> None:
    """``TerminateProcess`` on Windows, ``SIGKILL`` to the group on POSIX."""
    if os.name == "nt":
        PROCESS_TERMINATE = 0x0001
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            return
        try:
            kernel32.TerminateProcess(ctypes.c_void_p(handle), 1)
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        return
    import signal

    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except ProcessLookupError:
        return


# ---------------------------------------------------------------------------
# configuration and protocol helpers
# ---------------------------------------------------------------------------


def write_config(
    root: Path,
    *,
    log_file: Path | None = None,
    log_to_file: bool = True,
    level: str = "INFO",
    save_dir: Path | None = None,
    discovery_max_pages: int | None = None,
    extra: dict[str, Any] | None = None,
) -> Path:
    config: dict[str, Any] = {
        "save_dir": str(save_dir or (Path(root) / "downloads")),
        "headless": True,
        "max_retries": 1,
        "timeout_seconds": 30,
        "browser": {"strategy": "playwright", "headless": True},
        "download": {
            "max_pages": 5,
            "discovery_max_pages": discovery_max_pages,
            "download_delay": 0.0,
        },
        "logging": {
            "level": level,
            "log_to_file": log_to_file,
            "log_file": str(log_file or (Path(root) / "logs" / "adapter.log")),
        },
        "pages": [],
        "companies": [],
        "test_cases": [],
    }
    if extra:
        config.update(extra)
    path = Path(root) / "config.json"
    path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
    )
    return path


def write_raw_config(root: Path, text: str, name: str = "config.json") -> Path:
    path = Path(root) / name
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def one_json(stdout: str) -> dict[str, Any]:
    assert stdout.strip(), "success stdout must contain one JSON document"
    value = json.loads(stdout)
    assert isinstance(value, dict)
    return value


def error_json(stderr: str) -> dict[str, Any]:
    lines = [line for line in stderr.splitlines() if line.strip()]
    assert lines, "failure stderr must carry the structured error JSON"
    value = json.loads(lines[-1])
    assert isinstance(value, dict)
    return value


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        records.append(json.loads(stripped))
    return records


def home_entries() -> set[str]:
    return {entry.name for entry in Path.home().iterdir()}


def wait_for(predicate, *, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = datetime.now(timezone.utc).timestamp() + timeout
    while datetime.now(timezone.utc).timestamp() < deadline:
        if predicate():
            return True
        threading.Event().wait(interval)
    return False


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


__all__ = [
    "ANNOUNCEMENT_TITLE",
    "BOOTSTRAP",
    "BUDGET",
    "DOCUMENT_ID",
    "FILING_DATE",
    "HTML_CHALLENGE",
    "Loopback",
    "NAME",
    "NON_PDF_BYTES",
    "ORG",
    "PDF_BYTES",
    "PDF_PATH",
    "PDF_SHA256",
    "SEC",
    "SOURCE_URL",
    "TRANSPORT_URL",
    "WORKTREE",
    "announcement_row",
    "candidate_payload",
    "cli_command",
    "cli_env",
    "collect",
    "descendant_pids",
    "descendant_processes",
    "discovery_payload",
    "error_json",
    "fetch_payload",
    "free_port",
    "home_entries",
    "identity_payload",
    "one_json",
    "page_payload",
    "pid_alive",
    "read_jsonl",
    "run_cli",
    "start_cli",
    "terminate_tree",
    "wait_for",
    "write_config",
    "write_raw_config",
]
