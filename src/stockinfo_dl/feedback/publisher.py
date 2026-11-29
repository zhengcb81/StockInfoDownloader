"""Publish and replay SID observations with their original acknowledgement."""

from __future__ import annotations

from ..feedback.feedback_candidate_capture import digest
from ..feedback.feedback_files import exclusive_file
from ..feedback.feedback_files import native_path
from ..feedback.feedback_observation import FeedbackSink
from ..feedback.feedback_observation import OWNER
from ..feedback.feedback_observation import filter_details
from ..feedback.feedback_observation import is_safe_ref
from ..feedback.feedback_observation import make_observation
from ..feedback.feedback_observation import utc_now
from ..observability.logger import log
from .journal import ack_pending
from .journal import delivery_record
from .journal import read_pending
from .journal import save_pending
from .journal import write_json
from .journal import write_lines
from .layout import DEFERRED
from .layout import DELIVERED
from .layout import READY_SCHEMA
from .layout import observations_dir
from .layout import occurrence_id
from .layout import pending_dir
from .layout import resolve_target
from .layout import state_root
from .layout import establish_identity
from pathlib import Path
from typing import Any
from typing import Mapping
import json


def _ready_payload(observation: Mapping[str, Any], occurrence: str) -> dict[str, str]:
    """The ready marker: binds one publication to its original occurrence."""
    return {
        "schema_version": READY_SCHEMA,
        "owner": str(observation.get("owner") or OWNER),
        "origin_owner": str(observation.get("origin_owner") or OWNER),
        "run_id": str(observation["run_id"]),
        "attempt_id": str(observation["attempt_id"]),
        "step_id": str(observation["step_id"]),
        "check_id": str(observation["check_id"]),
        "occurrence_id": occurrence,
    }


def publish_to_inbox(
    inbox: Path,
    filename: str,
    observation: Mapping[str, Any],
    details: Mapping[str, Any] | None,
    occurrence: str,
    ready_writer: Any = None,
) -> None:
    """Deliver one observation triple; details and data before the marker."""

    write_ready = ready_writer if ready_writer is not None else write_json
    base = inbox / filename
    details_ref = None
    if details:
        safe = filter_details(details)
        if safe:
            # FB-SID 33: every native step records its observation time, on
            # the DIR path exactly as the explicit-OUT path does.
            safe.setdefault("observed_at", utc_now())
            row = {"details_ref": f"details:{observation['step_id']}", **safe}
            write_lines(
                Path(f"{base}.details.jsonl"),
                [json.dumps(row, ensure_ascii=False, sort_keys=True)],
            )
            details_ref = row["details_ref"]
    final = {**observation, **({"details_ref": details_ref} if details_ref else {})}
    write_lines(
        Path(f"{base}.jsonl"),
        [json.dumps(final, ensure_ascii=False, sort_keys=True)],
    )
    write_ready(Path(f"{base}.ready"), _ready_payload(final, occurrence))


class Publisher:
    """Save-before-ack publication of one observation at a time.

    ``publish`` never raises: every failure path returns ``DEFERRED`` and is
    counted, so diagnostics can never change a business result.  ``_write_ready``
    and ``_ack`` are isolated hooks so a harness can interrupt exactly between
    the transactional steps.
    """

    def __init__(
        self,
        *,
        run_id: str,
        attempt_id: str,
        version: str,
        target: tuple[str, Path] | None = None,
        state_root: Path | None = None,
    ) -> None:
        self.run_id = run_id
        self.attempt_id = attempt_id
        self.version = version
        self.root = state_root
        if target is None:
            target = resolve_target(state_root)
        self.target_kind, self.target_path = target
        self.write_failures = 0
        self.last_write_error: str | None = None
        self._sink_instance: Any = None

    def publish(
        self,
        *,
        step_id: str,
        check_id: str,
        expected: str,
        actual: str,
        disposition: str | None = None,
        issue_key: str | None = None,
        evidence_ref: str | None = None,
        parent_step_id: str | None = None,
        terminal_check_id: str | None = None,
        refusal_code: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> str:
        try:
            observation = make_observation(
                run_id=self.run_id,
                attempt_id=self.attempt_id,
                step_id=step_id,
                check_id=check_id,
                expected=expected,
                actual=actual,
                version=self.version,
                disposition=disposition,
                issue_key=issue_key,
                evidence_ref=evidence_ref,
                parent_step_id=parent_step_id,
                terminal_check_id=terminal_check_id,
                refusal_code=refusal_code,
            )
        except (ValueError, TypeError) as exc:
            self.write_failures += 1
            self.last_write_error = type(exc).__name__
            log.warning("feedback_observation_refused run_id=%s exception_type=%s",
                        self.run_id, self.last_write_error, exc_info=True)
            return DEFERRED
        return self.emit(observation, details)

    def emit(self, observation: dict[str, str], details: Mapping[str, Any] | None = None) -> str:
        try:
            if self.target_kind == "out":
                return self._deliver_out(observation["step_id"], observation, details)
            return self._deliver_dir(observation, details)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            self.write_failures += 1
            self.last_write_error = type(exc).__name__
            log.warning("feedback_delivery_deferred run_id=%s exception_type=%s",
                        self.run_id, self.last_write_error, exc_info=True)
            return DEFERRED

    def _deliver_out(
        self,
        step_id: str,
        observation: dict[str, str],
        details: Mapping[str, Any] | None,
    ) -> str:
        """Explicit OUT: the caller-owned single-use file, existing format."""
        sink = self._out_sink()
        details_ref = sink.write_details(step_id, details) if details else None
        if details_ref:
            observation = {**observation, "details_ref": details_ref}
        return DELIVERED if sink.emit(observation) else DEFERRED

    def _out_sink(self) -> Any:
        if self._sink_instance is None:

            self._sink_instance = FeedbackSink(
                self.target_path,
                run_id=self.run_id,
                attempt_id=self.attempt_id,
                version=self.version,
            )
        return self._sink_instance

    def _deliver_dir(self, observation: dict[str, str], details: Mapping[str, Any] | None) -> str:
        occurrence = occurrence_id(observation)
        with exclusive_file(state_root(self.root) / "delivery"):
            path, recorded = delivery_record(self.root, occurrence, digest(observation))
            if recorded.get("published"):
                self._ack(occurrence)
                return DELIVERED
            filename = recorded["delivery"]["filename"]
            wanted = {
                "kind": "dir",
                "filename": filename,
                "inbox": str(self.target_path),
            }
            if not save_pending(self.root, observation, wanted, details):
                return DEFERRED
            saved = json.loads(native_path(pending_dir(self.root) / f"{occurrence}.json").read_bytes())
            inbox = Path(saved["delivery"]["inbox"])
            self._deliver_triple(inbox, filename, observation, saved.get("details"), occurrence)
            write_json(path, {**recorded, "published": True})
            self._ack(occurrence)
            return DELIVERED

    def _deliver_triple(
        self,
        inbox: Path,
        filename: str,
        observation: Mapping[str, Any],
        details: Mapping[str, Any] | None,
        occurrence: str,
    ) -> None:
        publish_to_inbox(
            inbox,
            filename,
            observation,
            details,
            occurrence,
            ready_writer=self._write_ready,
        )

    def _write_ready(self, ready_path: Path, payload: Mapping[str, Any]) -> None:
        write_json(ready_path, payload)

    def _ack(self, occurrence: str) -> bool:
        return ack_pending(self.root, occurrence)


class NativeFeedbackSink(FeedbackSink):
    """Use the same ActionObservation protocol with durable native delivery."""

    def __init__(self, publisher: Publisher) -> None:
        # Existing candidate evidence uses the enclosing folder as its anchor.
        super().__init__(
            publisher.target_path / "native-sidecar",
            run_id=publisher.run_id,
            attempt_id=publisher.attempt_id,
            version=publisher.version,
        )
        self._publisher = publisher
        self._details: dict[str, dict[str, Any]] = {}

    def write_details(self, step_id: str, details: Mapping[str, Any]) -> str | None:
        safe = filter_details(details)
        if safe:
            self._details[step_id] = safe
            return f"details:{step_id}"
        return None

    def emit(self, observation: Mapping[str, str]) -> bool:
        details = self._details.pop(observation["step_id"], None)
        delivered = self._publisher.emit(dict(observation), details) == DELIVERED
        if not delivered:
            self.write_failures += 1
            self.last_write_error = self._publisher.last_write_error
        return delivered


def command_sink(version: str, *, identity: tuple[str, str] | None = None) -> FeedbackSink:
    target = resolve_target()
    if target[0] == "out":
        if identity is not None:
            return FeedbackSink(target[1], run_id=identity[0], attempt_id=identity[1], version=version)
        return FeedbackSink.from_env(version=version)
    run_id, attempt_id = identity if identity is not None else establish_identity()
    return NativeFeedbackSink(Publisher(
        run_id=run_id, attempt_id=attempt_id, version=version, target=target,
    ))


def _redeliver(root: Path | None, saved: Mapping[str, Any]) -> bool:
    observation = saved.get("observation")
    delivery = saved.get("delivery")
    occurrence = saved.get("occurrence_id")
    if (
        not isinstance(observation, dict)
        or not isinstance(delivery, dict)
        or not isinstance(occurrence, str)
    ):
        return False
    filename = delivery.get("filename")
    if delivery.get("kind") != "dir" or not (
        isinstance(filename, str) and is_safe_ref(filename)
    ):
        return False
    inbox = Path(delivery.get("inbox") or observations_dir(root))
    try:
        with exclusive_file(state_root(root) / "delivery"):
            if not native_path(pending_dir(root) / f"{occurrence}.json").is_file():
                return False  # another reader already confirmed this record
            path, recorded = delivery_record(root, occurrence, digest(observation))
            if not recorded.get("published"):
                publish_to_inbox(inbox, filename, observation, saved.get("details"), occurrence)
                write_json(path, {**recorded, "published": True})
            return ack_pending(root, occurrence)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        log.debug("republish deferred: %s", type(exc).__name__)
        return False


def republish(root: Path | None = None) -> dict[str, int]:
    """Redeliver every pending occurrence with its recorded delivery identity."""
    result = {"delivered": 0, "deferred": 0, "unreadable": 0}
    for saved in read_pending(root):
        if not isinstance(saved, dict):
            result["unreadable"] += 1
            continue
        if _redeliver(root, saved):
            result["delivered"] += 1
        else:
            result["deferred"] += 1
    return result
