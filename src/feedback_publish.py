"""Compatibility entry for owner feedback delivery."""

from .stockinfo_dl.feedback.feedback_publish import (
    DEFERRED, DELIVERED, ENV_DIR, ENV_STATE_ROOT, LEDGER_SCHEMA, ORDINARY_VERSION,
    PENDING_SCHEMA, READY_SCHEMA, RECEIPT_SCHEMA, NativeFeedbackSink, OrdinaryRunFeedback,
    Publisher, RunReceipt, ack_pending, command_sink, establish_identity, finish_receipt,
    main, occurrence_id, observations_dir, pending_dir, read_pending, read_receipts,
    republish, resolve_target, run_receipt_path, runs_dir, save_pending, state_root,
    task_step_id, write_checkpoint, write_startup_receipt,
)

__all__ = [
    "DEFERRED",
    "DELIVERED",
    "ENV_DIR",
    "ENV_STATE_ROOT",
    "LEDGER_SCHEMA",
    "NativeFeedbackSink",
    "ORDINARY_VERSION",
    "OrdinaryRunFeedback",
    "PENDING_SCHEMA",
    "Publisher",
    "READY_SCHEMA",
    "RECEIPT_SCHEMA",
    "RunReceipt",
    "ack_pending",
    "command_sink",
    "establish_identity",
    "finish_receipt",
    "main",
    "observations_dir",
    "occurrence_id",
    "pending_dir",
    "read_pending",
    "read_receipts",
    "republish",
    "resolve_target",
    "run_receipt_path",
    "runs_dir",
    "save_pending",
    "state_root",
    "task_step_id",
    "write_checkpoint",
    "write_startup_receipt",
]

if __name__ == "__main__":
    from .stockinfo_dl.observability.entrypoint import bootstrap

    bootstrap()
    raise SystemExit(main())
