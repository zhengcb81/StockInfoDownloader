"""Bind ordinary task outcomes and command receipts to an invocation."""

from __future__ import annotations

from ..feedback.feedback_candidate_capture import digest
from ..feedback.feedback_observation import request_step_id
from ..observability.logger import log
from .journal import finish_receipt
from .journal import write_checkpoint
from .journal import write_startup_receipt
from .layout import DEFERRED
from .layout import DELIVERED
from .layout import ORDINARY_VERSION
from .layout import establish_identity
from .layout import resolve_target
from .layout import state_root
from .publisher import Publisher
from typing import Any
from typing import Mapping


def task_step_id(task_key: Mapping[str, Any]) -> str:
    """Stable per-task step id derived from the business request intent."""

    return request_step_id("download", dict(task_key))


class RunReceipt:
    """One owner run ledger, independent of any observation destination."""

    def __init__(
        self,
        *,
        entry: str,
        version: str,
        identity: tuple[str, str] | None = None,
        enabled: bool = True,
    ):
        self.identity = identity if identity is not None else establish_identity()
        self.root = state_root()
        self._entry = entry
        self._version = version
        self._enabled = enabled
        self.available = (
            write_startup_receipt(*self.identity, root=self.root, entry=entry, version=version)
            if enabled
            else True
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    def activate(self) -> bool:
        """Materialize a deferred receipt on demand (e.g., on failure)."""
        if self._enabled:
            return self.available
        self._enabled = True
        self.available = write_startup_receipt(
            *self.identity, root=self.root, entry=self._entry, version=self._version
        )
        return self.available

    def checkpoint(self, step_id: str, details: Mapping[str, Any]) -> bool:
        if not self._enabled:
            return True
        written = write_checkpoint(*self.identity, step_id, details, root=self.root)
        self.available = self.available and written
        return written

    def finish(self, terminal: Mapping[str, Any]) -> bool:
        if not self._enabled:
            return True
        written = finish_receipt(*self.identity, terminal, root=self.root)
        self.available = self.available and written
        return written


class OrdinaryRunFeedback:
    """Identity, startup receipt and settlement publication for one run.

    The instance is created *before* argument parsing and any side effect.
    All publication is best-effort and counted on ``write_failures``; the
    business result stays untouched even when every writable medium refuses.
    """

    def __init__(self, *, version: str = ORDINARY_VERSION, identity: tuple[str, str] | None = None) -> None:
        self.receipt = RunReceipt(entry="ordinary", version=version, identity=identity)
        self.run_id, self.attempt_id = self.receipt.identity
        self.version = version
        self.root = self.receipt.root
        target = resolve_target(self.root)
        self.target_kind, self.target_path = target
        self.publisher = Publisher(
            run_id=self.run_id,
            attempt_id=self.attempt_id,
            version=version,
            target=target,
            state_root=self.root,
        )
        self.write_failures = 0
        if not self.receipt.available:
            self.write_failures += 1

    def checkpoint(self, step_id: str, details: Mapping[str, Any]) -> None:
        if not self.receipt.checkpoint(step_id, details):
            self.write_failures += 1
            log.warning("ordinary_checkpoint_unavailable run_id=%s attempt_id=%s step_id=%s",
                        self.run_id, self.attempt_id, step_id)

    # ── per-task observations ─────────────────────────────────────────

    def task_started(self, *, stock_code: str, task_key: Mapping[str, Any]) -> str:
        step_id = task_step_id(task_key)
        self._publish(
            step_id=step_id,
            check_id="action-started",
            expected="started",
            actual="started",
            disposition="expected",
            terminal_check_id="ordinary-download-task",
            details={
                "action": "ordinary-download",
                "code_site": "main.py:download",
                "stock_code": stock_code,
            },
        )
        return step_id

    def task_finished(
        self,
        *,
        step_id: str,
        stock_code: str,
        success: bool,
        stage: str,
        error_code: str | None = None,
        cause_chain: list[str] | None = None,
        cause_types: list[str] | None = None,
        executed_state: str = "attempted",
    ) -> None:
        self._publish(
            step_id=step_id,
            check_id="ordinary-download-task",
            expected="completed",
            actual="completed" if success else "failed",
            disposition="expected" if success else "deviation",
            issue_key=None if success else "ordinary-task-failed",
            details={
                "action": "ordinary-download",
                "code_site": "main.py:download",
                "stock_code": stock_code,
                "stage": stage,
                "executed_state": executed_state,
                "error_code": error_code,
                "cause_chain": cause_chain,
                "cause_types": cause_types,
                "retried": False,
                "reused": False,
            },
        )

    def file_log_unavailable(self, *, cause_types: list[str]) -> None:
        """Record a file logging failure alongside the original business result."""
        self._publish(
            step_id="logging-setup",
            check_id="ordinary-file-log",
            expected="configured",
            actual="unavailable",
            disposition="deviation",
            details={
                "action": "ordinary-run",
                "code_site": "main.py:setup_logger",
                "stage": "logging",
                "source_result": "console_logging",
                "cause_types": cause_types,
            },
        )

    # ── run settlement ────────────────────────────────────────────────

    def settlement_step_id(self) -> str:
        return "settlement-" + digest([self.run_id, self.attempt_id])[:24]

    def run_refused(
        self,
        *,
        stage: str,
        exit_code: int,
        error_code: str | None = None,
        cause_chain: list[str] | None = None,
        cause_types: list[str] | None = None,
    ) -> None:
        """The run was refused before any task started (e.g. broken config,
        an unreadable companies list).

        The original run id, the stage and the native exception type chain
        stay on record; ``not_sent`` is a known fact because nothing was
        dispatched.  ``exit_code`` keeps the business status the entry returned.
        """
        self._publish(
            step_id=self.settlement_step_id(),
            check_id="ordinary-run-settlement",
            expected="all_completed",
            actual="not_started",
            disposition="expected",
            refusal_code="invalid_arguments" if stage == "arguments" else None,
            details={
                "action": "ordinary-run",
                "code_site": "main.py:main",
                "stage": stage,
                "executed_state": "not_started",
                "sent": "not_sent",
                "attempted": 0,
                "exit_code": exit_code,
                "error_code": error_code,
                "cause_chain": cause_chain,
                "cause_types": cause_types,
            },
        )
        self._finish_receipt({"result": "not_started", "exit_code": exit_code})

    def run_finished(self, *, exit_code: int, settlement: Mapping[str, int]) -> str:
        """Publish the business settlement of the launch.

        ``settlement`` is the runner's own tally: ``attempted`` counts the
        sub-items that really started.  A launch in which nothing started and
        nothing was skipped is an explicit empty work list (``no_tasks``) --
        legitimate and expected, never "all tasks completed"; a launch whose
        companies were all already completed keeps ``all_completed`` with
        ``attempted: 0`` and the skip count.
        """
        attempted = int(settlement.get("attempted", 0) or 0)
        succeeded = int(settlement.get("succeeded", 0) or 0)
        failed = int(settlement.get("failed", 0) or 0)
        skipped = int(settlement.get("skipped", 0) or 0)
        if attempted == 0 and skipped == 0:
            actual = "no_tasks"
        elif failed == 0:
            actual = "all_completed"
        elif succeeded > 0:
            actual = "partial"
        else:
            actual = "all_failed"
        details: dict[str, Any] = {
            "action": "ordinary-run",
            "code_site": "main.py:main",
            "attempted": attempted,
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
            "exit_code": exit_code,
        }
        if attempted == 0:
            # Nothing started, so nothing could have been sent.
            details["executed_state"] = "not_started"
            details["sent"] = "not_sent"
        self._publish(
            step_id=self.settlement_step_id(),
            check_id="ordinary-run-settlement",
            expected="all_completed",
            actual=actual,
            disposition="expected" if failed == 0 else "deviation",
            details=details,
        )
        self._finish_receipt({"result": actual, "exit_code": exit_code})
        return actual

    # ── internals ─────────────────────────────────────────────────────

    def _publish(self, **kwargs: Any) -> str:
        try:
            status = self.publisher.publish(**kwargs)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            self.write_failures += 1
            log.warning("ordinary_feedback_publish_failed run_id=%s exception_type=%s",
                        self.run_id, type(exc).__name__, exc_info=True)
            return DEFERRED
        if status != DELIVERED:
            self.write_failures += 1
        return status

    def _finish_receipt(self, terminal: Mapping[str, Any]) -> None:
        if not self.receipt.finish(terminal):
            self.write_failures += 1
