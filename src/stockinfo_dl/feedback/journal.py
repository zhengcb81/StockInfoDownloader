"""Own durable run, pending-delivery and checkpoint records."""

from __future__ import annotations

from ..feedback.feedback_candidate_capture import canonical_bytes
from ..feedback.feedback_files import atomic_text
from ..feedback.feedback_files import exclusive_file
from ..feedback.feedback_files import native_path
from ..feedback.feedback_observation import OWNER
from ..feedback.feedback_observation import filter_details
from ..feedback.feedback_observation import is_safe_ref
from ..feedback.feedback_observation import utc_now
from ..observability.logger import log
from ..observability.runtime_steps import implementation_version
from .layout import LEDGER_SCHEMA
from .layout import PENDING_SCHEMA
from .layout import RECEIPT_SCHEMA
from .layout import deliveries_dir
from .layout import occurrence_id
from .layout import pending_dir
from .layout import read_receipt_header
from .layout import run_key
from .layout import run_scope
from .layout import run_write_path
from .layout import runs_dir
from .layout import state_root
from collections import defaultdict
from math import isfinite
from pathlib import Path
from typing import Any
from typing import Mapping
import json
import os


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    with atomic_text(path) as stream:
        json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")


def write_lines(path: Path, lines: list[str]) -> None:
    with atomic_text(path) as stream:
        for line in lines:
            stream.write(line.rstrip("\n") + "\n")


def save_pending(
    root: Path | None,
    observation: Mapping[str, Any],
    delivery: Mapping[str, Any],
    details: Mapping[str, Any] | None,
) -> bool:
    """Persist the pending record for ``observation`` before any delivery."""
    try:
        occ = occurrence_id(observation)
        path = native_path(pending_dir(root) / f"{occ}.json")
        safe_details = filter_details(details or {})
        if safe_details:
            safe_details.setdefault("observed_at", utc_now_pub())
        payload = {
            "schema_version": PENDING_SCHEMA,
            "occurrence_id": occ,
            "observation": dict(observation),
            "delivery": dict(delivery),
            "details": safe_details or None,
        }
        if path.exists():
            # Same occurrence: keep the first pending content; a re-send must
            # never replace the original evidence with a changed payload.
            saved = json.loads(path.read_text(encoding="utf-8"))
            return saved.get("observation") == dict(observation)
        write_json(path, payload)
        return True
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        log.debug("feedback pending save refused: %s", type(exc).__name__)
        return False


def ack_pending(root: Path | None, occurrence: str) -> bool:
    """Acknowledge (drop) the pending record after durable delivery."""
    try:
        native_path(pending_dir(root) / f"{occurrence}.json").unlink(missing_ok=True)
        return True
    except OSError as exc:
        log.debug("feedback pending ack refused: %s", type(exc).__name__)
        return False


def delivery_record(
    root: Path | None, occurrence: str, observation_digest: str
) -> tuple[Path, dict]:
    """Read or create the original delivery under the owner publication lock."""
    path = native_path(deliveries_dir(root) / f"{occurrence}.json")
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        saved = {
            "schema_version": LEDGER_SCHEMA,
            "occurrence_id": occurrence,
            "delivery": {"kind": "dir", "filename": f"feedback-{occurrence[:32]}"},
            "observation_digest": observation_digest,
        }
        write_json(path, saved)
    if (
        saved.get("observation_digest") not in (None, observation_digest)
        or not is_safe_ref((saved.get("delivery") or {}).get("filename"))
    ):
        raise ValueError("conflicting delivery identity")
    return path, saved


def write_startup_receipt(
    run_id: str, attempt_id: str, *, root: Path | None = None,
    entry: str | None = None, version: str | None = None,
) -> bool:
    """Mark the run as started; called before any side effect."""
    if not (is_safe_ref(run_id) and is_safe_ref(attempt_id)):
        return False
    try:
        with exclusive_file(state_root(root) / "run-receipts"):
            path = run_write_path(root, run_id, attempt_id)
            if path.exists():
                saved = read_receipt_header(path)
                # An existing receipt is never rewritten by startup.
                return saved is not None and run_scope(saved, path) == (run_id, attempt_id)
            payload = {
                "schema_version": RECEIPT_SCHEMA,
                "owner": OWNER,
                "run_id": run_id,
                "attempt_id": attempt_id,
                "started_at": utc_now_pub(),
                "terminal": None,
            }
            if entry is not None:
                payload["entry"] = entry
            if version is not None:
                payload["version"] = version
                payload["implementation"] = implementation_version()
            write_json(path, payload)
            return True
    except OSError as exc:
        log.debug("startup receipt unavailable: %s", type(exc).__name__)
        return False


def finish_receipt(
    run_id: str,
    attempt_id: str,
    terminal: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> bool:
    """Record the terminal state; the first terminal wins, never overwritten."""
    if not (is_safe_ref(run_id) and is_safe_ref(attempt_id)):
        return False
    try:
        with exclusive_file(state_root(root) / "run-receipts"):
            path = run_write_path(root, run_id, attempt_id)
            if path.exists():
                saved = read_receipt_header(path)
                if saved is None or run_scope(saved, path) != (run_id, attempt_id):
                    return False
                if saved["terminal"] is not None:
                    return True
                payload = {**saved, "terminal": dict(terminal), "finished_at": utc_now_pub()}
            else:
                payload = {
                    "schema_version": RECEIPT_SCHEMA,
                    "owner": OWNER,
                    "run_id": run_id,
                    "attempt_id": attempt_id,
                    "started_at": utc_now_pub(),
                    "terminal": dict(terminal),
                }
            write_json(path, payload)
            return True
    except (OSError, ValueError) as exc:
        log.debug("run receipt unavailable: %s", type(exc).__name__)
        return False


def _receipt_view(
    scope: tuple[str, str], headers: list[tuple[bool, dict]], checkpoints: list[dict],
) -> dict:
    # Both legs build a partial presentation row and later attach derived
    # collections, so the row is a heterogeneous mapping from the start.
    row: dict[str, Any]
    if not headers:
        run_id, attempt_id = scope
        row = {"schema_version": RECEIPT_SCHEMA, "owner": OWNER,
               "run_id": run_id, "attempt_id": attempt_id,
               "terminal": None, "receipt_state": "checkpoint_only"}
    else:
        # The current key supplies presentation metadata. A terminal needs
        # agreement across every available copy that actually recorded one.
        row = dict(max(headers, key=lambda candidate: candidate[0])[1])
        settled = [value for _, value in headers if value["terminal"] is not None]
        if settled and any(value["terminal"] != settled[0]["terminal"] for value in settled):
            row["terminal"] = None
            row["receipt_state"] = "conflicting_terminal"
            row.pop("finished_at", None)
        elif settled and row["terminal"] is None:
            row["terminal"] = settled[0]["terminal"]
            if "finished_at" in settled[0]:
                row["finished_at"] = settled[0]["finished_at"]
    if checkpoints:
        row["checkpoints"] = sorted(checkpoints, key=lambda event: event.get("observed_at", ""))
    return row


def read_receipts(root: Path | None = None) -> list[dict[str, Any]]:
    directory = native_path(runs_dir(root))
    paths = set(directory.glob("*.json"))
    paths.update(path.with_suffix(".json") for path in directory.glob("*.jsonl"))
    headers: dict[tuple[str, str], list[tuple[bool, dict]]] = defaultdict(list)
    checkpoints: dict[tuple[str, str], dict[tuple[bytes, int], dict]] = defaultdict(dict)
    for path in sorted(paths):
        header = read_receipt_header(path)
        header_scope = run_scope(header, path) if header is not None else None
        if header is not None and header_scope is not None:
            headers[header_scope].append((path.stem == run_key(*header_scope), header))
        occurrences: dict[tuple[tuple[str, str], bytes], int] = defaultdict(int)
        for event in _read_checkpoints(path.with_suffix(".jsonl")):
            if "run_id" in event or "attempt_id" in event:
                scope = run_scope(event, path)
            else:
                # A legacy step without coordinates requires its verified header.
                scope = header_scope
            if scope is None:
                continue
            step = {key: value for key, value in event.items() if key not in {"run_id", "attempt_id"}}
            identity = canonical_bytes(step)
            counter = scope, identity
            # Deduplicate an archived copy, preserving repeated steps in one journal.
            checkpoints[scope].setdefault((identity, occurrences[counter]), step)
            occurrences[counter] += 1
    return [
        _receipt_view(scope, headers[scope], list(checkpoints[scope].values()))
        for scope in sorted(headers.keys() | checkpoints.keys())
    ]


def write_checkpoint(
    run_id: str, attempt_id: str, step_id: str, details: Mapping[str, Any],
    *, root: Path | None = None,
) -> bool:
    """Record one already-known step before optional observation delivery."""
    if not all(is_safe_ref(item) for item in (run_id, attempt_id, step_id)):
        return False
    path = run_write_path(root, run_id, attempt_id).with_suffix(".jsonl")
    payload = {**filter_details(details), "step_id": step_id, "observed_at": utc_now_pub(),
               "run_id": run_id, "attempt_id": attempt_id}
    try:
        with exclusive_file(path), path.open("a+b") as stream:
            separator = b""
            if stream.seek(0, os.SEEK_END):
                stream.seek(-1, os.SEEK_END)
                separator = b"" if stream.read(1) == b"\n" else b"\n"
            stream.write(separator + (json.dumps(payload, ensure_ascii=True) + "\n").encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        return True
    except (OSError, ValueError, TypeError):
        log.debug("SID checkpoint could not be written", exc_info=True)
        return False


def _checkpoint_float(text: str) -> float | None:
    value = float(text)
    return value if isfinite(value) else None


def _read_checkpoints(path: Path) -> list[dict[str, Any]]:
    events = []
    try:
        with path.open("rb") as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                try:
                    # Older optional measurements may contain a nonfinite sentinel.
                    record = json.loads(line, parse_constant=lambda _: None, parse_float=_checkpoint_float)
                    if isinstance(record, dict) and is_safe_ref(record.get("step_id")):
                        coordinates = {key: record[key] for key in ("run_id", "attempt_id") if key in record}
                        events.append({**filter_details(record), "step_id": record["step_id"], **coordinates})
                except (UnicodeError, ValueError, TypeError, RecursionError):
                    log.warning("SID checkpoint could not be decoded", exc_info=True)
                    continue
    except FileNotFoundError:
        return events
    except OSError:
        log.warning("SID checkpoints are unreadable", exc_info=True)
    return events


def read_pending(root: Path | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(native_path(pending_dir(root)).glob("*.json")):
        try:
            rows.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            log.warning("SID receipt could not be read", exc_info=True)
    return rows


def utc_now_pub() -> str:
    """UTC timestamp for owner-private state (kept out of public payloads)."""

    return utc_now()
