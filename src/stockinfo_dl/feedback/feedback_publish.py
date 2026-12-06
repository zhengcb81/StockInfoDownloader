"""Run the published SID delivery and reconciliation CLI."""

from __future__ import annotations

import sqlite3

from ..feedback.feedback_observation import filter_details
from ..observability.entrypoint import bootstrap
from ..observability.logger import DiagnosticArgumentParser
from ..observability.logger import EntryOutcome
from ..observability.logger import diagnostic_file_failed
from ..observability.logger import diagnostic_notice
from ..observability.logger import entry_logging
from ..observability.logger import log
from ..observability.logger import machine_logging
from ..observability.runtime_steps import implementation_version
from .journal import ack_pending
from .journal import finish_receipt
from .journal import read_pending
from .journal import read_receipts
from .journal import save_pending
from .journal import write_startup_receipt
from .layout import DEFERRED
from .layout import DELIVERED
from .layout import ENV_DIR
from .layout import ENV_STATE_ROOT
from .layout import LEDGER_SCHEMA
from .layout import ORDINARY_VERSION
from .layout import PENDING_SCHEMA
from .layout import READY_SCHEMA
from .layout import RECEIPT_SCHEMA
from .layout import observations_dir
from .layout import occurrence_id
from .layout import pending_dir
from .layout import resolve_target
from .layout import runs_dir
from .layout import state_root
from .journal import write_checkpoint
from .layout import run_receipt_path
from .publisher import NativeFeedbackSink, Publisher, command_sink
from .publisher import republish
from .run_feedback import OrdinaryRunFeedback, RunReceipt
from .layout import establish_identity
from .run_feedback import task_step_id
from pathlib import Path
from typing import Any
import json


def _reconcile_report(root: Path | None) -> dict[str, Any]:
    """Cold-read reconcile summary.  Owner-private state, public-safe output:
    delivery inbox paths and raw detail payloads never leave the report."""

    pending = []
    for saved in read_pending(root):
        if not isinstance(saved, dict):
            pending.append({"schema_version": "unreadable"})
            continue
        delivery = saved.get("delivery")
        pending.append({
            "schema_version": saved.get("schema_version"),
            "occurrence_id": saved.get("occurrence_id"),
            "observation": saved.get("observation"),
            "delivery": {
                key: value
                for key, value in (delivery or {}).items()
                if key != "inbox"
            }
            if isinstance(delivery, dict)
            else delivery,
            "details": filter_details(saved.get("details") or {}),
        })
    return {"receipts": read_receipts(root), "pending": pending}


def main(argv: list[str] | None = None) -> int:
    bootstrap()
    identity = establish_identity()
    outcome = EntryOutcome()
    with machine_logging(), entry_logging("feedback-publish", identity, implementation_version(), state_root(),
                                          console=False, outcome=outcome) as (logging_available, _):
        return outcome.record(_main(argv, identity, logging_available))


def _main(argv: list[str] | None, identity: tuple[str, str], logging_available: bool) -> int:
    parser = DiagnosticArgumentParser(description="SID owner feedback delivery")
    parser.add_argument("command", choices=("republish", "reconcile"))
    parser.add_argument("--state-root", type=Path, default=None)
    parser.add_argument(
        "--json", action="store_true",
        help="accepted for callers; the summary is always one JSON document",
    )
    args = parser.parse_args(argv)
    log.info("entry_dispatch command=%s", args.command)
    try:
        if args.command == "republish":
            result: dict[str, Any] = republish(args.state_root)
        else:
            result = _reconcile_report(args.state_root)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        # Delivery reads the owner ledger and JSON sidecars: a closed database or
        # an unreadable saved receipt is an ordinary failure, and the original
        # cause chain must survive into the diagnostic entry.
        log.error("entry_failed stage=feedback-delivery command=%s exception_type=%s",
                  args.command, type(exc).__name__, exc_info=True)
        if not logging_available or diagnostic_file_failed():
            diagnostic_notice(identity)
        return 1
    log.info("entry_finished command=%s exit_code=0", args.command)
    if not logging_available or diagnostic_file_failed():
        diagnostic_notice(identity)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))  # protocol-stdout: the one JSON document
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ENV_DIR",
    "ENV_STATE_ROOT",
    "PENDING_SCHEMA",
    "READY_SCHEMA",
    "RECEIPT_SCHEMA",
    "LEDGER_SCHEMA",
    "DELIVERED",
    "DEFERRED",
    "ORDINARY_VERSION",
    "OrdinaryRunFeedback",
    "Publisher",
    "ack_pending",
    "establish_identity",
    "finish_receipt",
    "main",
    "occurrence_id",
    "pending_dir",
    "observations_dir",
    "read_pending",
    "read_receipts",
    "republish",
    "resolve_target",
    "runs_dir",
    "save_pending",
    "state_root",
    "task_step_id",
    "write_startup_receipt",
    # Compatibility re-exports: the CLI diagnostic helpers and the legacy
    # ``src/feedback_publish.py`` entry consume these through this module.
    "NativeFeedbackSink",
    "RunReceipt",
    "command_sink",
    "run_receipt_path",
    "write_checkpoint",
]
