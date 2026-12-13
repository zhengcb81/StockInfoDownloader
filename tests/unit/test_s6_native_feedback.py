"""Native S6 feedback contracts with real stdin, stdout and stderr."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

from src.stockinfo_dl.feedback.feedback_publish import run_receipt_path
from tests.native_process_fixture import native_run, native_start

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.regression
SECRET = "sk-fixtureS6StandaloneToken"
HOST_ENV = {
    "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE",
    "TMP", "TEMP", "TMPDIR", "LD_LIBRARY_PATH",
}
ENTRYPOINTS = {
    "ordinary": [str(ROOT / "main.py")],
    "adapter": ["-m", "src.company_wiki_adapter_cli"],
    "feedback-owner": ["-m", "src.feedback_owner"],
    "feedback-publish": ["-m", "src.feedback_publish"],
}


@pytest.fixture()
def offline(tmp_path):
    guard = tmp_path / "offline"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import sys\n"
        "def no_network(event, args):\n"
        "    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto'):\n"
        "        raise AssertionError('S6 offline fixture')\n"
        "sys.addaudithook(no_network)\n",
        encoding="utf-8",
    )
    env = {key: value for key, value in os.environ.items() if key.upper() in HOST_ENV}
    env.update(
        PYTHONPATH=os.pathsep.join((str(guard), str(ROOT))),
        PYTHONUTF8="1",
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        RESEARCH_FEEDBACK_STATE_ROOT=str(tmp_path / "state"),
        RESEARCH_FEEDBACK_OUT=str(tmp_path / "observations.jsonl"),
        RESEARCH_FEEDBACK_RUN_ID="s6-native-log",
        RESEARCH_FEEDBACK_ATTEMPT_ID="bad-input",
    )
    return env


def _entry(entry, *args):
    return [sys.executable, "-B", *ENTRYPOINTS[entry], *map(str, args)]


@pytest.mark.parametrize("entry", ENTRYPOINTS)
def test_parse_refusal_has_a_safe_correlated_native_log(tmp_path, offline, entry):
    result = native_run(
        _entry(entry, f"--unknown-{SECRET}", "bad"), cwd=tmp_path, env=offline,
        capture_output=True, timeout=15, check=False,
    )
    assert result.returncode == 2 and not result.stdout
    assert b"usage:" in result.stderr and SECRET.encode() not in result.stderr
    content = (tmp_path / "state" / "logs" / f"{entry}.log").read_text(encoding="utf-8")
    assert "s6-native-log" in content and "bad-input" in content
    assert "arguments" in content and "SystemExit" in content
    assert "entry=" + entry in content and re.search(r"code_version=src-[A-Za-z0-9._-]+", content)
    assert SECRET not in content and str(tmp_path) not in content


def test_owner_machine_refusal_preserves_wire_and_root_error(tmp_path, offline):
    result = native_run(
        _entry("feedback-owner", "--db", tmp_path / "owner.sqlite", "reconcile"),
        cwd=tmp_path, env=offline, input=f'{{"private":"{SECRET}",'.encode(),
        capture_output=True, timeout=15, check=False,
    )
    assert result.returncode == 2 and not result.stdout
    assert json.loads(result.stderr) == {"error": "sid_feedback_action_rejected"}
    assert not (tmp_path / "owner.sqlite").exists()
    content = (tmp_path / "state" / "logs" / "feedback-owner.log").read_text(encoding="utf-8")
    assert "s6-native-log" in content and "bad-input" in content
    assert "reconcile" in content and "JSONDecodeError" in content
    assert re.search(r"feedback_owner[.]py:\d+", content)
    assert SECRET not in content


def test_owner_dual_sink_failure_warns_without_invalidating_last_wire_line(tmp_path, offline):
    state = tmp_path / "state"
    state.write_text("preserve", encoding="utf-8")
    (tmp_path / "observations.jsonl").mkdir()
    result = native_run(
        _entry("feedback-owner", "--db", tmp_path / "owner.sqlite", "reconcile"),
        cwd=tmp_path, env=offline, input=b"{", capture_output=True, timeout=15, check=False,
    )
    assert result.returncode == 2 and not result.stdout
    lines = result.stderr.splitlines()
    assert json.loads(lines[-1]) == {"error": "sid_feedback_action_rejected"}
    assert any(b"diagnostics unavailable" in line and b"s6-native-log" in line for line in lines[:-1])
    assert state.read_text(encoding="utf-8") == "preserve"
    assert not (tmp_path / "owner.sqlite").exists()


@pytest.mark.parametrize("legacy_started", [False, True])
def test_distinct_sid_runs_with_same_legacy_filename_keep_separate_evidence(tmp_path, offline, legacy_started):
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    cases = (
        (("a__b", "c"), b"{", "payload", "JSONDecodeError"),
        (("a", "b__c"), b"{}", "request", "ValueError"),
    )
    state = Path(offline["RESEARCH_FEEDBACK_STATE_ROOT"])
    if legacy_started:
        legacy = state / "runs" / "a__b__c.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({
            "schema_version": "sid-run-receipt/1", "owner": "stockinfo-dl-simple",
            "run_id": "a__b", "attempt_id": "c", "terminal": None,
            "started_at": "2026-11-27T10:00:00+00:00",
        }), encoding="utf-8")
        legacy.with_suffix(".jsonl").write_bytes(b'{"step_id":"legacy-checkpoint","sent":"not_sent"}\n')
    for (run, attempt), body, _, _ in cases:
        env = {**offline, "RESEARCH_FEEDBACK_RUN_ID": run, "RESEARCH_FEEDBACK_ATTEMPT_ID": attempt}
        refusal = native_run(
            _entry("adapter", "discover", "--config", config), cwd=tmp_path, env=env,
            input=body, capture_output=True, timeout=15,
        )
        assert refusal.returncode == 1 and not refusal.stdout
        assert json.loads(refusal.stderr.splitlines()[-1])["error"]["code"]

    cold = native_run(
        _entry("feedback-publish", "reconcile", "--json"), cwd=tmp_path, env=offline,
        capture_output=True, timeout=15,
    )
    assert cold.returncode == 0, cold.stderr
    restored = {(row["run_id"], row["attempt_id"]): row for row in json.loads(cold.stdout)["receipts"]}
    assert set(restored) == {scope for scope, _, _, _ in cases}
    for scope, _, stage, exception_type in cases:
        row = restored[scope]
        assert row["terminal"] == {"result": "failed", "exit_code": 1}
        failure, = [item for item in row["checkpoints"] if item.get("executed_state") == "failed"]
        assert failure["stage"] == stage and failure["sent"] == "not_sent"
        assert exception_type in failure["cause_types"]
    if legacy_started:
        original = restored[("a__b", "c")]
        assert original["started_at"] == "2026-11-27T10:00:00+00:00"
        assert original["checkpoints"][0]["step_id"] == "legacy-checkpoint"
        assert not run_receipt_path(state, "a__b", "c").exists()
    assert run_receipt_path(state, "a", "b__c").is_file()
    assert len(list((state / "runs").glob("*.json"))) == 2


@pytest.mark.parametrize("header", ["absent", "present"])
def test_collided_legacy_log_keeps_each_explicit_owner_without_guessing(
    tmp_path, offline, header,
):
    from src.stockinfo_dl.feedback.feedback_publish import finish_receipt, write_checkpoint, write_startup_receipt

    state = Path(offline["RESEARCH_FEEDBACK_STATE_ROOT"])
    legacy = state / "runs" / "a__b__c.json"
    scopes = (("a__b", "c"), ("a", "b__c"))
    originals = []
    for scope, cause in zip(scopes, ("JSONDecodeError", "ValueError")):
        assert write_startup_receipt(*scope, root=state)
        assert write_checkpoint(*scope, "failed-input", {
            "stage": "payload", "sent": "not_sent", "cause_types": [cause],
        }, root=state)
        assert finish_receipt(*scope, {"result": "failed", "exit_code": 1}, root=state)
        originals.append(run_receipt_path(state, *scope))
    optional_corruption = (
        b'{"step_id":"valid-step","run_id":"a","attempt_id":"b__c","sent":"not_sent",'
        b'"budget_usage":{"elapsed_seconds":NaN,"response_bytes_used":1e999}}\n'
    )
    archived = (b'{"step_id":"unlabeled-legacy","sent":"not_sent"}\n'
                + b"".join(path.with_suffix(".jsonl").read_bytes() for path in originals)
                + optional_corruption)
    if header == "present":
        legacy.write_bytes(originals[0].read_bytes())
    for path in originals:
        path.unlink()
        path.with_suffix(".jsonl").unlink()
    legacy.with_suffix(".jsonl").write_bytes(archived)
    before = {path: path.read_bytes() for path in legacy.parent.iterdir() if path.is_file()}

    reply = native_run(
        _entry("feedback-publish", "reconcile", "--json"), cwd=tmp_path, env=offline,
        capture_output=True, timeout=15,
    )
    assert reply.returncode == 0, reply.stderr
    rows = {(row["run_id"], row["attempt_id"]): row for row in json.loads(reply.stdout)["receipts"]}
    assert set(rows) == set(scopes)
    assert rows[scopes[0]]["terminal"] == (
        {"result": "failed", "exit_code": 1} if header == "present" else None
    )
    assert rows[scopes[1]]["terminal"] is None
    assert {"step_id": "valid-step", "sent": "not_sent"} in rows[scopes[1]]["checkpoints"]
    for index, cause in enumerate(("JSONDecodeError", "ValueError")):
        steps = rows[scopes[index]]["checkpoints"]
        assert [step["cause_types"] for step in steps if step["step_id"] == "failed-input"] == [[cause]]
        assert any(step["step_id"] == "unlabeled-legacy" for step in steps) == (
            header == "present" and index == 0
        )
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("archived_terminal", ["absent", "same", "conflicting"])
def test_cold_read_combines_native_archives_under_one_original_sid_scope(
    tmp_path, offline, archived_terminal,
):
    from src.stockinfo_dl.feedback.feedback_publish import finish_receipt, write_checkpoint, write_startup_receipt

    state = Path(offline["RESEARCH_FEEDBACK_STATE_ROOT"])
    scope = ("same__historical-run", "attempt")
    assert write_startup_receipt(*scope, root=state)
    assert write_checkpoint(*scope, "first-failure", {
        "sent": "not_sent", "cause_types": ["JSONDecodeError"],
    }, root=state)
    assert finish_receipt(*scope, {"result": "failed", "exit_code": 1}, root=state)
    current = run_receipt_path(state, *scope)
    legacy = current.with_name("__".join(scope) + ".json")
    archive = current.with_suffix(".jsonl").read_bytes()
    legacy.with_suffix(".jsonl").write_bytes(archive)
    assert write_checkpoint(*scope, "other-stage", {"sent": "not_sent"}, root=state)
    if archived_terminal != "absent":
        older = json.loads(current.read_bytes())
        if archived_terminal == "conflicting":
            older["terminal"] = {"result": "completed", "exit_code": 0}
        legacy.write_text(json.dumps(older), encoding="utf-8")
    before = {path: path.read_bytes() for path in current.parent.iterdir() if path.is_file()}

    reply = native_run(
        _entry("feedback-publish", "reconcile", "--json"), cwd=tmp_path, env=offline,
        capture_output=True, timeout=15,
    )
    assert reply.returncode == 0, reply.stderr
    row, = json.loads(reply.stdout)["receipts"]
    assert (row["run_id"], row["attempt_id"]) == scope
    assert [event["step_id"] for event in row["checkpoints"]] == ["first-failure", "other-stage"]
    if archived_terminal == "conflicting":
        assert row["terminal"] is None and row["receipt_state"] == "conflicting_terminal"
        assert "finished_at" not in row
    else:
        assert row["terminal"] == {"result": "failed", "exit_code": 1}
        assert "receipt_state" not in row
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("damage", ["directory", "torn", "wrong-scope"])
def test_cold_read_keeps_original_checkpoint_when_run_receipt_is_unavailable(
    tmp_path, offline, damage,
):
    run, attempt = "s6__native-log", "bad__input"
    offline.update(RESEARCH_FEEDBACK_RUN_ID=run, RESEARCH_FEEDBACK_ATTEMPT_ID=attempt)
    state = Path(offline["RESEARCH_FEEDBACK_STATE_ROOT"])
    receipt = run_receipt_path(state, run, attempt)
    receipt.parent.mkdir(parents=True)
    if damage == "directory":
        receipt.mkdir()
        original = receipt / "preserve.txt"
        original.write_bytes(b"preserve")
    elif damage == "torn":
        original = receipt
        original.write_bytes(b'{"run_id":')
    else:
        original = receipt
        original.write_text(json.dumps({
            "schema_version": "sid-run-receipt/1", "owner": "stockinfo-dl-simple",
            "run_id": "different-run", "attempt_id": attempt,
            "terminal": {"result": "completed", "exit_code": 0},
        }), encoding="utf-8")
    before = original.read_bytes()

    blocked = Path(offline["RESEARCH_FEEDBACK_OUT"])
    blocked.mkdir()
    sentinel = blocked / "preserve.txt"
    sentinel.write_bytes(b"public sink is unavailable")
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    refusal = native_run(
        _entry("adapter", "discover", "--config", config), cwd=tmp_path, env=offline,
        input=f'{{"private":"{SECRET}",'.encode(), capture_output=True, timeout=15,
    )
    assert refusal.returncode == 1 and not refusal.stdout
    assert json.loads(refusal.stderr.splitlines()[-1])["error"]["code"] == "upstream_unavailable"
    native_bytes = receipt.with_suffix(".jsonl").read_bytes()
    assert b"JSONDecodeError" in native_bytes

    cold = native_run(
        _entry("feedback-publish", "reconcile", "--json"), cwd=tmp_path, env=offline,
        capture_output=True, timeout=15,
    )
    assert cold.returncode == 0, cold.stderr
    restored, = json.loads(cold.stdout)["receipts"]
    assert (restored["run_id"], restored["attempt_id"]) == (run, attempt)
    assert restored["receipt_state"] == "checkpoint_only" and restored["terminal"] is None
    assert "started_at" not in restored
    failures = [row for row in restored["checkpoints"] if row.get("executed_state") == "failed"]
    cause, = failures
    assert cause["stage"] == "payload" and cause["sent"] == "not_sent"
    assert "JSONDecodeError" in cause["cause_types"]
    assert SECRET.encode() not in cold.stdout
    assert original.read_bytes() == before
    assert receipt.with_suffix(".jsonl").read_bytes() == native_bytes
    assert list(blocked.iterdir()) == [sentinel]


@pytest.fixture()
def long_log_target(tmp_path):
    from src.stockinfo_dl.feedback.feedback_files import native_path

    with TemporaryDirectory(prefix="#owner%-", dir=native_path(tmp_path, descendants=True)) as owned:
        log_dir = tmp_path / Path(owned).name / ("p" * 80) / ("q" * 80) / ("r" * 80)
        native_path(log_dir).mkdir(parents=True)
        yield log_dir / "diagnostics.log"


def test_parallel_native_rotation_keeps_all_records_and_filters_credentials(tmp_path, offline, long_log_target):
    from src.stockinfo_dl.feedback.feedback_files import native_path

    target = long_log_target
    script = '''
import sys
from src.logger import setup_logger
logger = setup_logger(console=False, log_file=sys.argv[1], max_bytes=1024, backup_count=45)
for index in range(80):
    logger.warning(
        "observed-%s-%03d Basic Zml4dHVyZTp0b2tlbg== sk-fixtureS6StandaloneToken "
        "tvly-fixtureS6Standalone ghp_fixtureS6Standalone AIzaFixtureS6Standalone",
        sys.argv[2], index,
    )
'''
    children = [
        native_start(
            [sys.executable, "-B", "-c", script, str(target), label], cwd=tmp_path,
            env=offline, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for label in ("one", "two")
    ]
    try:
        for child in children:
            stdout, stderr = child.communicate(timeout=20)
            assert child.returncode == 0, stderr
            assert not stdout and not stderr
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate()
    paths = [
        path for path in native_path(target.parent).glob("diagnostics.log*")
        if path.name == "diagnostics.log" or path.suffix[1:].isdigit()
    ]
    assert len(paths) > 1
    content = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    assert sorted(re.findall(r"observed-(?:one|two)-[0-9]{3}", content)) == [
        f"observed-{label}-{index:03d}" for label in ("one", "two") for index in range(80)
    ]
    for value in (
        "Zml4dHVyZTp0b2tlbg==", SECRET, "tvly-fixtureS6Standalone",
        "ghp_fixtureS6Standalone", "AIzaFixtureS6Standalone",
    ):
        assert value not in content



def test_failed_download_record_writes_redacted_legacy_shape(tmp_path, offline):
    path = tmp_path / "failed.json"
    source = r'''
from src.downloader import FailedDownloadLogger
import sys
sink = FailedDownloadLogger(sys.argv[1])
sink.record("600000", "Synthetic", "Fixture",
            "https://fixture-user:fixture-password@localhost/report.pdf?token=fixture-secret",
            "Authorization: Basic\n\tZml4dHVyZTp0b2tlbg== request sk-fixtureS6StandaloneToken")
sink.flush()
'''
    result = native_run(
        [sys.executable, "-B", "-c", source, str(path)], cwd=tmp_path,
        env=offline, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    content = path.read_text(encoding="utf-8")
    record, = json.loads(content)
    assert {"timestamp", "stock_code", "stock_name", "file_name", "url", "error"} == set(record)
    assert record["stock_code"] == "600000" and "localhost/report.pdf" in record["url"]
    for value in ("fixture-user", "fixture-password", "fixture-secret", "Zml4dHVyZTp0b2tlbg==", SECRET):
        assert value not in content


def test_rotation_survives_a_real_reader_holding_the_active_file(tmp_path, offline):
    path = tmp_path / "held.log"
    before = "held-prior " + "x" * 100 + "\n"
    path.write_bytes(before.encode())
    source = '''
import sys
from src.logger import setup_logger
logger = setup_logger(console=False, log_file=sys.argv[1], max_bytes=100, backup_count=3)
logger.warning("written-while-held")
'''
    with path.open("rb") as reader:
        result = native_run([sys.executable, "-B", "-c", source, str(path)], cwd=tmp_path,
                            env=offline, capture_output=True, timeout=15)
        assert not result.stdout and not result.stderr and result.returncode == 0
        assert reader.read().startswith(before.encode())
        if os.name == "nt":
            assert path.read_bytes().startswith(before.encode())
    contents = "\n".join(
        file.read_text(encoding="utf-8")
        for file in tmp_path.glob("held.log*")
        if file.suffix in (".log", ".1", ".2", ".3")
    )
    assert contents.count("held-prior") == 1 and contents.count("written-while-held") == 1


def test_native_truncated_body_keeps_sent_and_cold_reconcile_read_only(tmp_path, offline):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from tests.unit.test_provider_runtime_artifact import CANDIDATE

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "15000")
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            self.wfile.write(b"%PDF-" + b"x" * 1000)

    config = tmp_path / "config.json"
    log_path = tmp_path / "configured.log"
    config.write_text(json.dumps({
        "save_dir": str(tmp_path / "raw"),
        "logging": {"log_file": str(log_path)},
    }), encoding="utf-8")
    staging = tmp_path / "stage"
    staging.mkdir()
    old = staging / "preserved.pdf"
    old.write_bytes(b"%PDF-old")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            bootstrap = ROOT / "tests" / "fixtures" / "g5_provider"
            native_env = {**offline, "PYTHONPATH": os.pathsep.join((str(bootstrap), str(ROOT))),
                          "G5_LOOPBACK": f"http://127.0.0.1:{server.server_port}"}
            result = native_run(
                _entry("adapter", "fetch", "--config", config, "--staging-dir", staging),
                cwd=tmp_path, env=native_env, input=json.dumps({
                    "adapter_payload_json": json.dumps(CANDIDATE),
                    "acquisition_budget": {"schema_version": "1.0", "max_response_bytes": 20000,
                                           "timeout_seconds": 5, "max_cost_usd": "0"},
                }).encode(),
                capture_output=True, timeout=15,
            )
            assert result.returncode == 1 and not result.stdout
            assert json.loads(result.stderr.splitlines()[-1])["error"]["code"] == "upstream_unavailable"
            assert len(calls) == 1 and calls[0].endswith(".PDF")
            content = log_path.read_text(encoding="utf-8")
            assert "phase=transport sent=sent" in content
            assert "CninfoApiError" in content and "AdapterError" in content
            assert re.search(r"cninfo_http[.]py:\d+ _copy_response", content)
            assert old.read_bytes() == b"%PDF-old" and list(staging.iterdir()) == [old]
            reconciled = native_run(
                _entry("feedback-publish", "reconcile", "--json"), cwd=tmp_path, env=offline,
                capture_output=True, timeout=15,
            )
            assert reconciled.returncode == 0, reconciled.stderr
            report = json.loads(reconciled.stdout)
            assert report["receipts"] and "s6-native-log" in reconciled.stdout.decode()
            assert len(calls) == 1  # Neither retry nor another provider transport on cold reconcile.
        finally:
            server.shutdown()
            thread.join()



@pytest.mark.parametrize("after_dispatch", [False, True], ids=["waiting-input", "headers-received"])
def test_force_stop_is_cold_readable_without_new_transport(tmp_path, offline, after_dispatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread
    from time import monotonic, sleep
    from tests.unit.test_provider_runtime_artifact import CANDIDATE

    releases = Event()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", "15000")
            self.end_headers()
            self.wfile.flush()
            releases.wait(15)

    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    stage = tmp_path / "stage"
    run_dir = tmp_path / "state" / "runs"
    run_file = run_receipt_path(run_dir.parent, "s6-native-log", "bad-input")
    checkpoint_file = run_file.with_suffix(".jsonl")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            bootstrap = ROOT / "tests" / "fixtures" / "g5_provider"
            env = {**offline, "PYTHONPATH": os.pathsep.join((str(bootstrap), str(ROOT))),
                   "G5_LOOPBACK": f"http://127.0.0.1:{server.server_port}"}
            child = native_start(
                _entry("adapter", "fetch", "--config", config, "--staging-dir", stage),
                cwd=tmp_path, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            try:
                if after_dispatch:
                    child.stdin.write(json.dumps({
                        "adapter_payload_json": json.dumps(CANDIDATE),
                    }).encode())
                    child.stdin.close()
                expected = "headers_received" if after_dispatch else "awaiting_input"
                deadline = monotonic() + 12
                while monotonic() < deadline:
                    if checkpoint_file.exists() and expected in checkpoint_file.read_text(encoding="utf-8"):
                        break
                    if child.poll() is not None:
                        pytest.fail(f"native child exited before the {expected} checkpoint")
                    sleep(0.02)
                else:
                    pytest.fail(f"native child did not record the {expected} checkpoint")
                assert child.poll() is None
                child.kill()
                child.wait(timeout=10)
                assert child.returncode != 0
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
                for pipe in (child.stdin, child.stdout, child.stderr):
                    pipe.close()
            releases.set()
            first = run_file.read_bytes()
            before_calls = tuple(calls)
            assert len(before_calls) == int(after_dispatch)
            readback = native_run(
                _entry("feedback-publish", "reconcile", "--json"),
                cwd=tmp_path, env=offline, capture_output=True, timeout=15,
            )
            assert readback.returncode == 0, readback.stderr
            receipt, = json.loads(readback.stdout)["receipts"]
            assert (receipt["run_id"], receipt["attempt_id"], receipt["terminal"]) == (
                "s6-native-log", "bad-input", None,
            )
            assert any(row["executed_state"] == expected for row in receipt["checkpoints"])
            assert run_file.read_bytes() == first
            if after_dispatch:
                from tests.unit.test_feedback_owner import OWNER, occurrence, request

                sidecar = tmp_path / "observations.jsonl"
                started, = [row for row in map(json.loads, sidecar.read_text(encoding="utf-8").splitlines())
                            if row["check_id"] == "action-started"]
                started = {"origin_owner": OWNER, **started}
                occurrence_id = occurrence(started)
                action = request("reconcile", {"observation": started, "occurrence_id": occurrence_id}, [occurrence_id])
                db = tmp_path / "owner.sqlite"
                check = native_run(
                    _entry("feedback-owner", "--db", db, "--sidecar", sidecar, "reconcile"),
                    cwd=tmp_path, env=offline, input=json.dumps(action).encode(),
                    capture_output=True, timeout=15,
                )
                assert check.returncode == 0, check.stderr
                assert json.loads(check.stdout)["result"] == {
                    "status": "cost_unknown", "cost_state": "unknown", "job_status": "unconfirmed",
                    "evidence_ref": f"sid-occurrence:{occurrence_id}",
                }
                assert not db.exists()
            assert tuple(calls) == before_calls
            assert not list(stage.glob("*.pdf"))
        finally:
            releases.set()
            server.shutdown()
            thread.join()



def test_held_archive_resumes_once_without_repeating_prior_shifts(tmp_path, offline):
    path = tmp_path / "archive.log"
    path.write_bytes(b"old-active " + b"x" * 1050 + b"\n")
    for index in range(1, 4):
        (tmp_path / f"archive.log.{index}").write_bytes(f"old-archive-{index}\n".encode())

    source = '''
import sys
from src.logger import setup_logger
logger = setup_logger(console=False, log_file=sys.argv[1], max_bytes=1024, backup_count=4)
for field in sys.argv[2:]:
    logger.warning("native-%s", field)
'''

    def child(*labels):
        result = native_run([sys.executable, "-B", "-c", source, str(path), *labels],
                            cwd=tmp_path, env=offline, capture_output=True, timeout=15)
        assert result.returncode == 0 and not result.stdout and not result.stderr

    with (tmp_path / "archive.log.1").open("rb") as held:
        child("while-1", "while-2", "while-3")
        assert held.read() == b"old-archive-1\n"
    child("after-release")
    assert not list(tmp_path.glob("archive.log.rotating.*"))
    content = "\n".join(file.read_text(encoding="utf-8") for file in tmp_path.glob("archive.log*")
                        if file.suffix != ".lock")
    for message in (
        "old-active", "old-archive-1", "old-archive-2", "old-archive-3",
        "native-while-1", "native-while-2", "native-while-3", "native-after-release",
    ):
        assert content.count(message) == 1


def test_token_shaped_operation_identity_is_repeatable_and_cold_readable(tmp_path, offline):
    from tests.unit.test_feedback_owner import occurrence, request

    run_id = "sk-fixture-run-label"
    attempt_id = "tvly-fixture-attempt-label"
    env = {
        **offline,
        "RESEARCH_FEEDBACK_RUN_ID": run_id,
        "RESEARCH_FEEDBACK_ATTEMPT_ID": attempt_id,
    }
    del env["RESEARCH_FEEDBACK_OUT"]
    config = tmp_path / "config.json"
    config.write_text('{"logging":{"log_to_file":false}}', encoding="utf-8")
    adapter = _entry("adapter", "discover", "--config", config)
    state = tmp_path / "state"
    receipt_path = run_receipt_path(state, run_id, attempt_id)
    first_receipt = None
    for _ in range(2):
        failure = native_run(
            adapter, cwd=tmp_path, env=env, input=b'{"entity":"Fixture"}',
            capture_output=True, timeout=15,
        )
        assert failure.returncode == 1 and not failure.stdout
        assert json.loads(failure.stderr.splitlines()[-1])["error"]["message"] == "security_id is required for CN discovery"
        assert run_id.encode() not in failure.stderr and attempt_id.encode() not in failure.stderr
        persisted = receipt_path.read_bytes()
        if first_receipt is None:
            first_receipt = persisted
        else:
            assert persisted == first_receipt

    cold = native_run(
        _entry("feedback-publish", "reconcile", "--json"), cwd=tmp_path, env=env,
        capture_output=True, timeout=15,
    )
    assert cold.returncode == 0, cold.stderr
    original, = json.loads(cold.stdout)["receipts"]
    assert (original["run_id"], original["attempt_id"]) == (run_id, attempt_id)
    assert original["terminal"] == {"result": "failed", "exit_code": 1}
    log_text = (state / "logs" / "adapter.log").read_text(encoding="utf-8")
    assert "run_id=<redacted>" in log_text and "attempt_id=<redacted>" in log_text
    assert run_id not in log_text and attempt_id not in log_text

    observations = state / "observations"
    rows = [
        json.loads(line)
        for path in sorted(observations.glob("feedback-*.jsonl"))
        if not path.name.endswith(".details.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 2
    assert {(row["run_id"], row["attempt_id"]) for row in rows} == {(run_id, attempt_id)}
    started, = [row for row in rows if row["check_id"] == "action-started"]
    started = {"origin_owner": started["owner"], **started}
    key = occurrence(started)
    action = request("reconcile", {"observation": started, "occurrence_id": key}, [key])
    owner_db = tmp_path / "owner.sqlite"
    owner = native_run(
        _entry("feedback-owner", "--db", owner_db, "--sidecar-dir", observations, "reconcile"),
        cwd=tmp_path, env=env, input=json.dumps(action).encode(), capture_output=True, timeout=15,
    )
    assert owner.returncode == 0, owner.stderr
    assert json.loads(owner.stdout)["result"] == {
        "status": "known", "cost_state": "not_applicable", "job_status": "failed",
        "evidence_ref": f"sid-occurrence:{key}",
    }
    assert not owner_db.exists()


@pytest.fixture
def held_win32_source():
    from contextlib import contextmanager
    import ctypes
    from ctypes import wintypes

    @contextmanager
    def hold(path):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            with pytest.raises(PermissionError):
                path.read_bytes()
            yield
        finally:
            assert close(handle)

    return hold


@pytest.mark.windows_only
@pytest.mark.skipif(os.name != "nt", reason="Win32 mandatory exclusive-sharing behavior")
@pytest.mark.parametrize(
    ("entry", "asset", "arguments"),
    [
        ("ordinary", "stockinfo_dl/cli/company_wiki_adapter_cli.py", ("--help",)),
        ("adapter", "stockinfo_dl/adapters/browser.py", ("--help",)),
        ("feedback-owner", "stockinfo_dl/adapters/browser.py", ()),
        ("feedback-publish", "stockinfo_dl/adapters/browser.py", ("reconcile", "--json")),
    ],
)
def test_unrelated_win32_source_handle_cannot_gate_healthy_cli(
    tmp_path, offline, held_win32_source, entry, asset, arguments,
):
    from shutil import copy2, copytree, ignore_patterns

    copytree(ROOT / "src", tmp_path / "src", ignore=ignore_patterns("__pycache__"))
    copy2(ROOT / "main.py", tmp_path / "main.py")
    env = {
        **offline,
        "PYTHONPATH": os.pathsep.join((str(tmp_path / "offline"), str(tmp_path))),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    owner_db = tmp_path / "untouched.sqlite"
    if entry == "ordinary":
        command = [sys.executable, "-B", str(tmp_path / "main.py"), *arguments]
    elif entry == "feedback-owner":
        command = _entry(entry, "--db", owner_db, "get-action", "0" * 64)
    else:
        command = _entry(entry, *arguments)
    control = native_run(command, cwd=tmp_path, env=env, capture_output=True, timeout=15)
    assert control.returncode == 0 and control.stdout
    run_dir = tmp_path / "state" / "runs"
    saved = {path.name: path.read_bytes() for path in run_dir.glob("*.json")}
    with held_win32_source(tmp_path / "src" / asset):
        result = native_run(command, cwd=tmp_path, env=env, capture_output=True, timeout=15)
    assert result.returncode == control.returncode
    assert result.stdout == control.stdout
    if entry == "ordinary":
        def strip_clock(output):
            return re.sub(rb"\[[0-9-]+ [0-9:]+\]", b"[time]", output)

        assert strip_clock(result.stderr) == strip_clock(control.stderr)
    else:
        assert result.stderr == control.stderr == b""
    assert not owner_db.exists()
    assert {path.name: path.read_bytes() for path in run_dir.glob("*.json")} == saved

    log = tmp_path / "state" / "logs" / f"{entry}.log"
    output = log.read_text(encoding="utf-8")
    assert re.search(r"code_version=src-[A-Za-z0-9._-]+", output)
    assert "code_version=unknown" not in output


def test_token_shaped_identity_stays_redacted_in_adapter_sink_warning(tmp_path, offline):
    run_id = "sk-fixture-run-label"
    attempt_id = "tvly-fixture-attempt-label"
    (tmp_path / "state").write_text("preserve", encoding="utf-8")
    (tmp_path / "observations.jsonl").mkdir()
    config = tmp_path / "config.json"
    config.write_text('{"logging":{"log_to_file":false}}', encoding="utf-8")
    env = {
        **offline,
        "RESEARCH_FEEDBACK_RUN_ID": run_id,
        "RESEARCH_FEEDBACK_ATTEMPT_ID": attempt_id,
    }
    failure = native_run(
        _entry("adapter", "discover", "--config", config),
        cwd=tmp_path, env=env, input=b'{"entity":"Fixture"}',
        capture_output=True, timeout=15,
    )
    assert failure.returncode == 1 and not failure.stdout
    assert run_id.encode() not in failure.stderr and attempt_id.encode() not in failure.stderr
    lines = failure.stderr.splitlines()
    assert b"SID diagnostics unavailable run_id=<redacted> attempt_id=<redacted>" in lines
    assert json.loads(lines[-1])["error"]["message"] == "security_id is required for CN discovery"


@pytest.mark.parametrize("entry", ("adapter", "ordinary"))
@pytest.mark.parametrize("scheme", ("Bearer", "Basic"))
def test_cli_refusal_redacts_entire_folded_auth_header(tmp_path, offline, entry, scheme):
    first = "sid-test-header-first"
    folds = ("sid-test-header-continuation", "sid-test-header-last")
    next_error = "separate parser detail remains visible"
    bad_arg = (
        f"Authorization: {scheme} {first}  \r\n"
        f"\t{folds[0]}\n    {folds[1]}\r\n{next_error}"
    )
    command = ("discover",) if entry == "adapter" else ("900001",)
    result = native_run(
        _entry(entry, *command, "--bad-arg", bad_arg),
        cwd=tmp_path, env=offline, capture_output=True, timeout=15,
    )
    assert result.returncode == 2 and not result.stdout
    stderr = result.stderr.decode("utf-8")
    assert "usage:" in stderr and "unrecognized arguments: --bad-arg" in stderr
    assert "Authorization: <redacted>" in stderr and next_error in stderr
    for secret in (first, *folds):
        assert secret not in stderr, "authentication argument was not fully redacted"

    state = tmp_path / "state"
    log = (state / "logs" / f"{entry}.log").read_text(encoding="utf-8")
    assert "run_id=s6-native-log" in log and "attempt_id=bad-input" in log
    assert "SystemExit" in log
    assert all(secret not in log for secret in (first, *folds))
    receipt_file = run_receipt_path(state, "s6-native-log", "bad-input")
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert receipt["entry"] == entry
    assert (receipt["run_id"], receipt["attempt_id"]) == ("s6-native-log", "bad-input")
    assert receipt["terminal"] == {"result": "not_started", "exit_code": 2}
