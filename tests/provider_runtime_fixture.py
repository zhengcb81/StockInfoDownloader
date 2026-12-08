"""Materialize the supported provider-only source artifact for isolated E2E."""

from pathlib import Path
import shutil

SRC = Path(__file__).resolve().parents[1] / "src"

# A source consumer need only the legacy CLI declaration and its real package
# dependencies. This artifact excludes the browser, ordinary downloader, and
# ordinary batch command, while exercising the same code as the full wheel.
RUNTIME_FILES = (
    "__init__.py",
    "company_wiki_adapter_cli.py",
    "stockinfo_dl/__init__.py",
    "stockinfo_dl/adapters/__init__.py",
    "stockinfo_dl/adapters/cninfo_api.py",
    "stockinfo_dl/adapters/cninfo_http.py",
    "stockinfo_dl/adapters/cninfo_identity.py",
    "stockinfo_dl/adapters/company_wiki_adapter.py",
    "stockinfo_dl/cli/__init__.py",
    "stockinfo_dl/cli/company_wiki_adapter_cli.py",
    "stockinfo_dl/cli/adapter_diagnostics.py",
    "stockinfo_dl/cli/adapter_input.py",
    "stockinfo_dl/cli/config.py",
    "stockinfo_dl/domain/__init__.py",
    "stockinfo_dl/domain/atomic_io.py",
    "stockinfo_dl/domain/cninfo_records.py",
    "stockinfo_dl/domain/disclosure_contract.py",
    "stockinfo_dl/domain/constants.py",
    "stockinfo_dl/domain/disclosure_matching.py",
    "stockinfo_dl/domain/exceptions.py",
    "stockinfo_dl/domain/report_metadata.py",
    "stockinfo_dl/domain/settings.py",
    "stockinfo_dl/domain/string_utils.py",
    "stockinfo_dl/domain/transport_states.py",
    "stockinfo_dl/feedback/__init__.py",
    "stockinfo_dl/feedback/feedback_candidate_capture.py",
    "stockinfo_dl/feedback/feedback_files.py",
    "stockinfo_dl/feedback/feedback_observation.py",
    "stockinfo_dl/feedback/feedback_publish.py",
    "stockinfo_dl/feedback/issue_ledger.py",
    "stockinfo_dl/feedback/journal.py",
    "stockinfo_dl/feedback/layout.py",
    "stockinfo_dl/feedback/observation_contract.py",
    "stockinfo_dl/feedback/publisher.py",
    "stockinfo_dl/feedback/run_feedback.py",
    "stockinfo_dl/feedback/sidecar.py",
    "stockinfo_dl/observability/__init__.py",
    "stockinfo_dl/observability/durable_log.py",
    "stockinfo_dl/observability/entrypoint.py",
    "stockinfo_dl/observability/logger.py",
    "stockinfo_dl/observability/redaction.py",
    "stockinfo_dl/observability/runtime_steps.py",
    "stockinfo_dl/ports/__init__.py",
    "stockinfo_dl/ports/acquisition_budget.py",
)


def copy_runtime(root: Path) -> None:
    package = root / "src"
    package.mkdir(parents=True)
    for name in RUNTIME_FILES:
        target = package / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SRC / name, target)
