"""Verify the installed SID executable paths and failure cold read without a provider."""

import argparse
import json
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir()
    python = args.python.absolute()
    state = work / "feedback"
    env = {key: val for key, val in os.environ.items()
           if not key.upper().startswith(("RESEARCH_FEEDBACK_", "PYTHONPATH"))}
    env.update(RESEARCH_FEEDBACK_STATE_ROOT=str(state), PYTHONUTF8="1")

    def run(executable, *arguments, input_text=None):
        return subprocess.run(
            [str(executable), *map(str, arguments)], cwd=work, env=env,
            input=input_text, capture_output=True, text=True, encoding="utf-8",
            timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def command(name, *arguments, input_text=None):
        suffix = ".exe" if os.name == "nt" else ""
        return run(python.parent / (name + suffix), *arguments, input_text=input_text)

    located = run(python, "-I", "-c", """
from importlib.metadata import distribution
from pathlib import Path
import sysconfig
import stockinfo_dl
from importlib.abc import MetaPathFinder
import sys


class NoBrowserInstalled(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'playwright' or fullname.startswith('playwright.'):
            raise ImportError('optional browser intentionally absent')


sys.meta_path.insert(0, NoBrowserInstalled())
from stockinfo_dl.cli import batch_cli
assert callable(batch_cli.main)
assert Path(stockinfo_dl.__file__).resolve().is_relative_to(Path(sysconfig.get_path('purelib')).resolve())
print(distribution('stockinfo-dl-simple').version)
""")
    assert located.returncode == 0, located.stderr

    env.update(RESEARCH_FEEDBACK_RUN_ID="wheel-batch-config", RESEARCH_FEEDBACK_ATTEMPT_ID="wheel-attempt")
    missing = command("sid-batch", "--config", "missing.json")
    assert missing.returncode != 0, missing.stdout

    env.update(RESEARCH_FEEDBACK_RUN_ID="wheel-adapter-request")
    adapter = command("sid-cwp-adapter", "discover", input_text="not-json")
    assert adapter.returncode != 0 and not adapter.stdout, adapter

    env.update(RESEARCH_FEEDBACK_RUN_ID="wheel-feedback-read")
    cold_action = command("sid-feedback-owner", "--db", "owner.sqlite", "get-action", "a" * 64)
    assert cold_action.returncode == 0, cold_action.stderr
    assert isinstance(json.loads(cold_action.stdout), dict)

    cold = run(python, "-I", "-m", "stockinfo_dl.feedback.feedback_publish", "reconcile",
               "--state-root", str(state))
    assert cold.returncode == 0, cold.stderr
    recovered = json.loads(cold.stdout)
    originals = {row["run_id"]: row for row in recovered["receipts"]}
    assert {"wheel-batch-config", "wheel-adapter-request"} <= originals.keys()
    for name in ("wheel-batch-config", "wheel-adapter-request"):
        entry = originals[name]
        assert entry["attempt_id"] == "wheel-attempt"
        assert entry["implementation"].startswith("src-")
    assert not (work / "downloads").exists()
    args.evidence.write_text(json.dumps({
        "version": located.stdout.strip(), "cold_read": sorted(originals),
        "commands": ["sid-batch", "sid-cwp-adapter", "sid-feedback-owner"],
        "provider_attempts": 0,
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
