"""Publish and append one owner observation to the selected sidecar."""

from __future__ import annotations

from ..feedback.feedback_files import native_path
from ..observability.logger import log
from .observation_contract import CHECK_ACTION_STARTED
from .observation_contract import ENV_ATTEMPT_ID
from .observation_contract import ENV_OUT
from .observation_contract import ENV_RUN_ID
from .observation_contract import filter_details
from .observation_contract import is_safe_ref
from .observation_contract import make_observation
from .observation_contract import utc_now
from pathlib import Path
from typing import Any
from typing import Mapping
import json
import os


class ActionObservation:
    """One action's ``started``/terminal observation pair.

    ``finish`` is idempotent, so a caller that reports a stable failure followed
    by generic cleanup cannot emit a second terminal event.  When an action
    leaves the scope without a terminal state, ``__exit__`` records ``unknown``
    and never swallows the exception.
    """

    def __init__(
        self,
        sink: "FeedbackSink",
        *,
        step_id: str,
        check_id: str,
        expected: str,
        parent_step_id: str | None = None,
    ) -> None:
        self._sink = sink
        self.step_id = step_id
        self.check_id = check_id
        self.expected = expected
        self.parent_step_id = parent_step_id
        self.finished = False
        self.actual = "started"

    @property
    def _base(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "run_id": self._sink.run_id,
            "attempt_id": self._sink.attempt_id,
            "step_id": self.step_id,
            "check_id": self.check_id,
            "expected": self.expected,
            "version": self._sink.version,
        }
        if self.parent_step_id is not None:
            base["parent_step_id"] = self.parent_step_id
        return base

    def begin(self) -> bool:
        emitted = self._sink.emit(make_observation(**{
            **self._base, "check_id": CHECK_ACTION_STARTED,
            "expected": "started", "actual": "started", "disposition": "expected",
            "terminal_check_id": self.check_id,
        }))
        if not emitted and self._sink.enabled:
            log.warning(
                "action_observation_begin_failed run_id=%s step_id=%s",
                self._sink.run_id, self.step_id,
            )
        return emitted

    def __enter__(self) -> "ActionObservation":
        self.begin()
        return self

    def finish(
        self,
        actual: str,
        *,
        disposition: str,
        issue_key: str | None = None,
        evidence_ref: str | None = None,
        details: Mapping[str, Any] | None = None,
        refusal_code: str | None = None,
    ) -> bool:
        if self.finished:
            return True
        details_ref = self._sink.write_details(self.step_id, details) if details else None
        emitted = self._sink.emit(
            make_observation(
                **self._base,
                actual=actual,
                disposition=disposition,
                issue_key=issue_key,
                evidence_ref=evidence_ref,
                details_ref=details_ref,
                refusal_code=refusal_code,
            )
        )
        if not emitted and self._sink.enabled:
            log.warning(
                "action_observation_finish_failed run_id=%s step_id=%s actual=%s",
                self._sink.run_id, self.step_id, actual,
            )
        self.actual = actual
        self.finished = True
        return emitted

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.finished:
            self.finish("unknown", disposition="unknown")


class FeedbackSink:
    """Single-writer UTF-8 JSONL emitter for one injected sidecar path."""

    def __init__(
        self,
        path: Path | None,
        *,
        run_id: str = "run-local",
        attempt_id: str = "try-1",
        version: str = "unknown",
    ) -> None:
        self.path = path
        self.run_id = run_id
        self.attempt_id = attempt_id
        self.version = version
        self.write_failures = 0
        self.last_write_error: str | None = None

    @classmethod
    def from_env(cls, *, version: str = "unknown") -> "FeedbackSink":
        raw = os.environ.get(ENV_OUT, "").strip()
        return cls(
            Path(raw) if raw else None,
            run_id=os.environ.get(ENV_RUN_ID, "run-local") or "run-local",
            attempt_id=os.environ.get(ENV_ATTEMPT_ID, "try-1") or "try-1",
            version=version,
        )

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def emit(self, observation: Mapping[str, str]) -> bool:
        """Append one line; write errors are counted and never propagated."""
        if self.path is None:
            return False
        line = json.dumps(observation, ensure_ascii=False, sort_keys=True)
        try:
            with native_path(self.path).open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
            return True
        except OSError as exc:  # diagnostics must not change the business result
            self.write_failures += 1
            self.last_write_error = type(exc).__name__
            log.warning(
                "feedback_write_failed stage=observation run_id=%s attempt_id=%s exception_type=%s",
                self.run_id, self.attempt_id, self.last_write_error, exc_info=True,
            )
            return False

    def write_details(self, step_id: str, details: Mapping[str, Any]) -> str | None:
        """Write whitelisted diagnostics to ``<sidecar>.details.jsonl``.

        Returns the opaque ``details_ref`` recorded on the observation, or
        ``None`` when no detail survived the whitelist or the write failed.
        """
        if self.path is None:
            return None
        safe = filter_details(details)
        # FB-SID 33: every native step records its observation time.  A caller
        # may override with its own UTC timestamp; otherwise stamp it here.
        safe.setdefault("observed_at", utc_now())
        ref = f"details:{step_id}"
        if not is_safe_ref(ref):
            return None
        document = {"details_ref": ref, **safe}
        target = Path(str(self.path) + ".details.jsonl")
        try:
            with native_path(target).open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(document, ensure_ascii=False, sort_keys=True) + "\n")
            return ref
        except OSError as exc:
            self.write_failures += 1
            self.last_write_error = type(exc).__name__
            log.warning(
                "feedback_write_failed stage=details run_id=%s attempt_id=%s exception_type=%s",
                self.run_id, self.attempt_id, self.last_write_error, exc_info=True,
            )
            return None

    def action(
        self,
        *,
        step_id: str,
        check_id: str,
        expected: str,
        parent_step_id: str | None = None,
    ) -> ActionObservation:
        return ActionObservation(
            self,
            step_id=step_id,
            check_id=check_id,
            expected=expected,
            parent_step_id=parent_step_id,
        )
