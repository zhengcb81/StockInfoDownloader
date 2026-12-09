"""D7 — P5-09 clean-install state: an offline wheel in a fresh isolated venv.

A wheel is built with ``pip wheel --no-build-isolation --no-index --no-deps``
from this worktree, installed into a brand-new ``venv`` with
``--no-index --no-deps``, and every ``[project.scripts]`` entry is then launched
from an **empty working directory with ``PYTHONPATH=""``**, so the shipped
console scripts can only resolve the installed package.

Because the empty-``PYTHONPATH`` contract leaves no place to inject the loopback
host mapping, the same ``sitecustomize`` module this suite uses is copied into
the venv's ``site-packages`` (after the install), which is equivalent to a host
mapping for that interpreter: ``PYTHONPATH`` stays empty and every request is
still real HTTP to ``127.0.0.1:0``.

The card's symlink/`WinError` items are covered in D6; this card proves the
installed artifact, the declared entry points, and the isolated main chain.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys

import pytest

from tests.e2e.p5_harness import (
    BOOTSTRAP,
    PDF_SHA256,
    WORKTREE,
    Loopback,
    one_json,
    page_payload,
    write_config,
)
from tests.native_process_fixture import native_run

EXPECTED_SCRIPTS = ("sid-batch", "sid-cwp-adapter", "sid-feedback-owner")

# Build/venv children must speak UTF-8 too: the venv lives under a profile path
# whose spelling is non-ASCII on this host, and the ANSI code page would mangle
# the printed path before the parent could resolve it.
_BUILD_ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def _venv_python(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _script_path(venv: Path, name: str) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / f"{name}.exe"
    return venv / "bin" / name


def _site_packages(venv: Path) -> Path:
    """Locate the venv's purelib from its layout (never from child stdout).

    Parsing a printed path back through the parent's stdout decoding is
    platform-code-page dependent; the venv layout is not.
    """
    windows_style = venv / "Lib" / "site-packages"
    if windows_style.is_dir():
        return windows_style
    matches = sorted(venv.glob("lib/python*/site-packages"))
    assert matches, f"no site-packages under {venv}"
    return matches[0]


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    root = tmp_path_factory.mktemp("p5d7-")
    dist = root / "dist"
    dist.mkdir()
    build = native_run(
        [
            sys.executable, "-m", "pip", "wheel",
            "--no-build-isolation", "--no-index", "--no-deps",
            "--wheel-dir", str(dist), str(WORKTREE),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(root), env=_BUILD_ENV, timeout=600, check=False,
    )
    assert build.returncode == 0, build.stderr
    wheels = sorted(dist.glob("*.whl"))
    assert len(wheels) == 1, f"expected one wheel, found {[w.name for w in wheels]}"

    venv = root / "venv"
    created = native_run(
        # ``--system-site-packages`` only makes the wheel's declared runtime
        # dependency (``requests``) importable without a network install.
        # ``--ignore-installed`` below forces the built wheel and all three
        # console scripts into this venv's own ``site-packages`` and
        # ``Scripts/``/``bin/``, shadowing any host editable or pre-existing
        # install.
        [sys.executable, "-m", "venv", "--system-site-packages", str(venv)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=_BUILD_ENV, timeout=300, check=False,
    )
    assert created.returncode == 0, created.stderr
    python = _venv_python(venv)
    assert python.is_file()

    installed_proc = native_run(
        [
            str(python), "-m", "pip", "install",
            "--no-index", "--no-deps", "--ignore-installed",
            str(wheels[0]),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(root), env=_BUILD_ENV, timeout=300, check=False,
    )
    assert installed_proc.returncode == 0, installed_proc.stderr
    for script_name in EXPECTED_SCRIPTS:
        assert _script_path(venv, script_name).is_file(), (
            f"console script {script_name!r} was not installed into the venv"
        )

    site_packages = _site_packages(venv)
    # Inject the loopback host mapping for this interpreter only; PYTHONPATH
    # stays empty in every child launched below.
    shutil.copy2(BOOTSTRAP / "sitecustomize.py", site_packages / "sitecustomize.py")

    work = root / "empty-work"
    work.mkdir()
    return {"root": root, "venv": venv, "python": python, "site_packages": site_packages,
            "work": work, "wheel": wheels[0]}


def _installed_env(work: Path, base_url: str) -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP",
        "RESEARCH_FEEDBACK_OUT", "RESEARCH_FEEDBACK_DIR",
        "RESEARCH_FEEDBACK_RUN_ID", "RESEARCH_FEEDBACK_ATTEMPT_ID",
    ):
        env.pop(name, None)
    env.update(
        {
            # The card's literal contract: an empty PYTHONPATH from an empty cwd.
            "PYTHONPATH": "",
            "P5_LOOPBACK": base_url,
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            # Owned state lives beside the empty directory, never inside it: the
            # working directory must stay pristine after every shipped entry.
            "RESEARCH_FEEDBACK_STATE_ROOT": str(work.parent / "feedback-state"),
            "SID_DIAGNOSTIC_LOG_DIR": str(work.parent / "diagnostics"),
            "SID_DIAGNOSTIC_FALLBACK_DIR": str(work.parent / "diagnostics-fallback"),
        }
    )
    return env


def _run_script(installed, name: str, *arguments: str, base_url: str,
                stdin_text: str | None = None, timeout: float = 180.0):
    work = installed["work"]
    return native_run(
        [str(_script_path(installed["venv"], name)), *arguments],
        input=stdin_text,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(work), env=_installed_env(work, base_url),
        timeout=timeout, check=False,
    )


def test_the_project_declares_exactly_the_three_shipped_scripts() -> None:
    text = (WORKTREE / "pyproject.toml").read_text(encoding="utf-8")
    section = text.split("[project.scripts]", 1)[1].split("[", 1)[0]
    declared = tuple(
        line.split("=", 1)[0].strip()
        for line in section.splitlines()
        if "=" in line and line.strip()
    )
    assert declared == EXPECTED_SCRIPTS


def test_installed_package_resolves_inside_the_venv_not_the_worktree(installed) -> None:
    probe = native_run(
        [
            # ``-I`` implies ``-E`` (environment ignored), so force UTF-8 on the
            # command line: the install path spells a non-ASCII profile name.
            str(installed["python"]), "-I", "-X", "utf8", "-c",
            "import json, sysconfig, stockinfo_dl\n"
            "from importlib.metadata import distribution\n"
            "print(json.dumps({\n"
            "    'module': stockinfo_dl.__file__,\n"
            "    'version': distribution('stockinfo-dl-simple').version,\n"
            "    'purelib': sysconfig.get_paths()['purelib'],\n"
            "}))\n",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(installed["work"]), env=_installed_env(installed["work"], "http://127.0.0.1:1"),
        timeout=120, check=False,
    )

    assert probe.returncode == 0, probe.stderr
    facts = json.loads(probe.stdout)
    module = Path(facts["module"]).resolve()
    assert module.is_relative_to(Path(facts["purelib"]).resolve())
    assert not module.is_relative_to(WORKTREE.resolve()), "the worktree must not shadow the install"
    assert facts["version"] == "2.0.0"


def test_every_shipped_script_runs_from_an_empty_directory(installed, tmp_path: Path) -> None:
    loopback = Loopback().start()
    try:
        loopback.pages = {"1": page_payload()}
        config = write_config(tmp_path, log_to_file=False)
        before = {path.name for path in installed["work"].iterdir()}

        batch = _run_script(installed, "sid-batch", "--config", str(config),
                            base_url=loopback.base)
        assert batch.returncode == 0, batch.stderr
        assert "No tasks to run" in batch.stderr

        adapter = _run_script(
            installed, "sid-cwp-adapter", "discover", "--config", str(config),
            base_url=loopback.base,
            stdin_text=json.dumps(
                {
                    "entity": "示例公司",
                    "market": "CN",
                    "security_id": "600000",
                    "document_kind": "annual_report",
                    "fiscal_year": 2024,
                    "org_id": "gshk0001211",
                }
            ),
        )
        assert adapter.returncode == 0, adapter.stderr
        assert one_json(adapter.stdout)["status"] == "ok"

        owner = _run_script(
            installed, "sid-feedback-owner",
            "--db", str(tmp_path / "owner.sqlite"),
            "get-action", "a" * 64,
            base_url=loopback.base,
        )
        assert owner.returncode == 0, owner.stderr
        assert isinstance(json.loads(owner.stdout), dict)

        assert {path.name for path in installed["work"].iterdir()} == before
    finally:
        loopback.stop()


def test_the_installed_chain_discovers_and_fetches_the_document(installed, tmp_path: Path) -> None:
    loopback = Loopback().start()
    try:
        loopback.pages = {"1": page_payload()}
        config = write_config(tmp_path, log_to_file=False)
        staging = tmp_path / "staging"

        discover = _run_script(
            installed, "sid-cwp-adapter", "discover", "--config", str(config),
            base_url=loopback.base,
            stdin_text=json.dumps(
                {
                    "entity": "示例公司",
                    "market": "CN",
                    "security_id": "600000",
                    "document_kind": "annual_report",
                    "fiscal_year": 2024,
                    "org_id": "gshk0001211",
                }
            ),
        )
        assert discover.returncode == 0, discover.stderr
        candidate = one_json(discover.stdout)["candidates"][0]
        assert candidate["provider_document_id"] == "900001001"

        fetch = _run_script(
            installed, "sid-cwp-adapter", "fetch", "--config", str(config),
            "--staging-dir", str(staging), base_url=loopback.base,
            stdin_text=json.dumps(
                {
                    **candidate,
                    "adapter_payload_json": json.dumps(candidate, ensure_ascii=False),
                }
            ),
        )
        assert fetch.returncode == 0, fetch.stderr
        receipt = one_json(fetch.stdout)["receipt"]
        assert receipt["content_sha256"] == PDF_SHA256
        assert Path(receipt["staged_path"]).read_bytes().startswith(b"%PDF-")
        assert receipt["adapter_version"] == "1.3.0"
        assert Path(receipt["staged_path"]).resolve().is_relative_to(staging.resolve())
    finally:
        loopback.stop()
