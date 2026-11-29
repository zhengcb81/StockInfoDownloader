"""Select the owner feedback root and immutable record paths."""

from __future__ import annotations

from .observation_contract import ENV_RUN_ID, ENV_ATTEMPT_ID, is_safe_ref
import uuid

from ..feedback.feedback_candidate_capture import IDENTITY
from ..feedback.feedback_candidate_capture import digest
from ..feedback.feedback_files import native_path
from ..feedback.feedback_observation import ENV_OUT
from ..feedback.feedback_observation import OWNER
from ..feedback.feedback_observation import is_safe_ref
from ..observability.logger import log
from pathlib import Path
from tempfile import gettempdir
from typing import Any
from typing import Mapping
import json
import os


ENV_DIR = "RESEARCH_FEEDBACK_DIR"


ENV_STATE_ROOT = "RESEARCH_FEEDBACK_STATE_ROOT"


PENDING_SCHEMA = "sid-pending-delivery/1"


READY_SCHEMA = "sid-ready/1"


RECEIPT_SCHEMA = "sid-run-receipt/1"


LEDGER_SCHEMA = "sid-delivery-ledger/1"


DELIVERED = "delivered"


DEFERRED = "deferred"


ORDINARY_VERSION = "ordinary-cli-1.0"


def state_root(root: Path | None = None) -> Path:
    """Owner-owned persistent state root for this machine."""
    if root is not None:
        return root
    raw = os.environ.get(ENV_STATE_ROOT, "").strip()
    if raw:
        return Path(raw)
    try:
        base = Path.home()
    except RuntimeError:
        # A noninteractive host can supply an explicit observation channel
        # without loading a user profile. Keep its owner state beside it.
        output = os.environ.get(ENV_OUT, "").strip()
        inbox = os.environ.get(ENV_DIR, "").strip()
        if output:
            base = Path(output).parent
        elif inbox:
            base = Path(inbox)
        else:
            base = Path(gettempdir())
    return base / ".stockinfo-dl-simple"


def observations_dir(root: Path | None = None) -> Path:
    return state_root(root) / "observations"


def pending_dir(root: Path | None = None) -> Path:
    return state_root(root) / "pending"


def runs_dir(root: Path | None = None) -> Path:
    return state_root(root) / "runs"


def run_key(run_id: str, attempt_id: str) -> str:
    # The ordered pair matters even when caller IDs include double underscores,
    # mixed case, or characters unsafe in Windows filenames.
    return "run-v2-" + digest([run_id, attempt_id])


def run_receipt_path(root: Path | None, run_id: str, attempt_id: str) -> Path:
    return native_path(runs_dir(root) / (run_key(run_id, attempt_id) + ".json"))


def run_write_path(root: Path | None, run_id: str, attempt_id: str) -> Path:
    current = run_receipt_path(root, run_id, attempt_id)
    if current.exists() or current.with_suffix(".jsonl").exists():
        return current
    if os.name == "nt" and (":" in run_id or ":" in attempt_id):
        return current
    legacy = current.with_name(f"{run_id}__{attempt_id}.json")
    header = read_receipt_header(legacy)
    if header is not None and run_scope(header, legacy) == (run_id, attempt_id):
        # Continue the existing owned pair without moving its original receipt.
        return legacy
    return current


def deliveries_dir(root: Path | None = None) -> Path:
    return state_root(root) / "deliveries"


def resolve_target(root: Path | None = None) -> tuple[str, Path]:
    """Publication target in priority order: OUT, then DIR, then state root."""
    raw = os.environ.get(ENV_OUT, "").strip()
    if raw:
        return ("out", Path(raw))
    raw = os.environ.get(ENV_DIR, "").strip()
    if raw:
        return ("dir", Path(raw))
    return ("dir", observations_dir(root))


def occurrence_id(observation: Mapping[str, Any]) -> str:
    """Canonical occurrence key: one original occurrence, one delivery."""
    row = {"owner": OWNER, "origin_owner": OWNER, **observation}
    for key in IDENTITY:
        value = row.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"occurrence identity missing {key}")
    return digest([row[key] for key in IDENTITY])


def run_scope(record: dict, path: Path) -> tuple[str, str] | None:
    run_id, attempt_id = record.get("run_id"), record.get("attempt_id")
    if not is_safe_ref(run_id) or not is_safe_ref(attempt_id):
        return None
    if path.stem in {run_key(run_id, attempt_id), f"{run_id}__{attempt_id}"}:
        return run_id, attempt_id
    return None


def read_receipt_header(path: Path) -> dict | None:
    try:
        row = json.loads(path.read_bytes())
        if (
            isinstance(row, dict) and row.get("schema_version") == RECEIPT_SCHEMA
            and row.get("owner") == OWNER and run_scope(row, path) is not None
            and "terminal" in row and (row["terminal"] is None or isinstance(row["terminal"], dict))
        ):
            return row
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError):
        log.warning("SID receipt could not be read", exc_info=True)
    return None


def establish_identity() -> tuple[str, str]:
    """Preserve valid caller coordinates for wire identity and cold lookup.

    Generate coordinates only for absent or malformed values. Pattern-based
    redaction applies to the diagnostic presentation, not to durable job IDs.
    """
    run_id = os.environ.get(ENV_RUN_ID, "").strip()
    attempt_id = os.environ.get(ENV_ATTEMPT_ID, "").strip()
    if not is_safe_ref(run_id):
        run_id = f"sid-run-{uuid.uuid4().hex}"
    if not is_safe_ref(attempt_id):
        attempt_id = f"try-{uuid.uuid4().hex}"
    return run_id, attempt_id
