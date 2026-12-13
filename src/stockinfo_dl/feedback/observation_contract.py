"""Validate persisted and native SID observations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Any
from typing import Iterable
from typing import Mapping
from typing import TypeGuard
import hashlib
import json
import re


SCHEMA_VERSION = "feedback-observation/1"


OWNER = "stockinfo-dl-simple"


ENV_OUT = "RESEARCH_FEEDBACK_OUT"


ENV_RUN_ID = "RESEARCH_FEEDBACK_RUN_ID"


ENV_ATTEMPT_ID = "RESEARCH_FEEDBACK_ATTEMPT_ID"


DISPOSITIONS = ("expected", "deviation", "unknown")


REQUIRED_FIELDS = (
    "schema_version",
    "owner",
    "run_id",
    "attempt_id",
    "step_id",
    "check_id",
    "expected",
    "actual",
)


OPTIONAL_FIELDS = (
    "issue_key",
    "evidence_ref",
    "version",
    "parent_step_id",
    "details_ref",
    "disposition",
    "origin_owner",
    "terminal_check_id",
    "refusal_code",
)


CHECK_ACTION_STARTED = "action-started"


CHECK_CANDIDATE_IDENTITY = "candidate-listing-identity"


CHECK_RAW_CANDIDATE_FILTER = "raw-candidate-filter"


CHECK_ACQUISITION_BUDGET = "acquisition-budget"


CHECK_STAGED_FETCH = "staged-fetch-receipt"


CHECK_ORDINARY_TASK = "ordinary-download-task"


CHECK_RUN_SETTLEMENT = "ordinary-run-settlement"


ISSUE_VERIFIED_ID_MISSING = "verified-candidate-id-missing"


ISSUE_VERIFIED_ID_MISMATCH = "verified-candidate-id-mismatch"


ISSUE_BATCH_MISSED_SUCCESS = "batch-missed-success"


ISSUE_ORDINARY_TASK_FAILED = "ordinary-task-failed"


DETAILS_ALLOWED_KEYS = (
    "action",
    # Wall-clock time of the native step (FB-SID 33: "记录公开操作、时间").
    "observed_at",
    "mode",
    "security_id",
    "announcement_ids",
    "provider_document_id",
    "budget_usage",
    "source_result",
    "error_code",
    "retryable",
    # Stable cause chain (FB-SID 33: "错误的稳定类型和原因链"), never raw
    # exception text: an ordered tuple of stable reason tokens.
    "cause_chain",
    "retried",
    "reused",
    # F4-SID-FAILURES detail keys: the failure stage, whether anything was
    # actually sent, how far execution got, and the run/task settlement.
    "stage",
    "sent",
    "executed_state",
    "stock_code",
    "exit_code",
    # F4-SID-START-INPUT: sub-items that really started; the business
    # settlement counts of the launch.
    "attempted",
    "succeeded",
    "failed",
    "skipped",
    "cause_types",
    # Coarse in-repo code location ("本仓相对代码位置"): a stable
    # ``file.py:site`` token, never a line-numbered stack frame.
    "code_site",
    "page",
    "target_page",
    "candidate_count",
    "files_confirmed",
    "attempt",
    "input_ref",
    "http_status",
    "coverage_partial",
    "coverage_reason",
)


def utc_now() -> str:
    """UTC ISO-8601 timestamp for an observation detail (no secret/path data)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def filter_details(details: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce raw diagnostics to the whitelisted, sanitized detail payload.

    Identity refs keep their native numeric-only validation, stable tokens
    must be opaque safe refs, counters must be plain integers, and everything
    outside the whitelist is dropped.  Raw exception text, paths, commands and
    URL queries can never pass through.
    """
    safe = {
        key: details[key]
        for key in DETAILS_ALLOWED_KEYS
        if key in details and details[key] is not None
    }
    # The business wire may include a malformed upstream identity. Keep it
    # there for its owner, but never copy arbitrary values into diagnostics.
    for name in ("provider_document_id", "security_id"):
        value = safe.get(name)
        if cninfo_announcement_ref(value) is None:
            safe.pop(name, None)
    if "announcement_ids" in safe:
        safe["announcement_ids"] = [value for value in safe["announcement_ids"]
                                    if cninfo_announcement_ref(value) is not None]
    for name in ("stage", "sent", "executed_state", "code_site", "observed_at"):
        value = safe.get(name)
        if not (isinstance(value, str) and is_safe_ref(value)):
            safe.pop(name, None)
    # Free-token fields stay token-only too: a raw exception message, path or
    # command can never travel under error_code/cause_chain/cause_types.
    for name in ("error_code", "action", "mode", "source_result", "input_ref", "coverage_reason"):
        value = safe.get(name)
        if not (isinstance(value, str) and is_safe_ref(value)):
            safe.pop(name, None)
    for name in ("cause_chain", "cause_types"):
        if name in safe:
            raw = safe[name]
            tokens = [item for item in (raw if isinstance(raw, (list, tuple)) else [])
                      if isinstance(item, str) and is_safe_ref(item)][:8]
            if tokens:
                safe[name] = tokens
            else:
                safe.pop(name, None)
    for name in ("retried", "reused", "retryable", "coverage_partial"):
        value = safe.get(name)
        if not isinstance(value, bool):
            safe.pop(name, None)
    if "budget_usage" in safe:
        usage = safe["budget_usage"]
        if not (
            isinstance(usage, dict)
            and all(
                isinstance(key, str)
                and is_safe_ref(key)
                and isinstance(item, (str, int, float))
                and (not isinstance(item, str) or is_safe_ref(item))
                for key, item in usage.items()
            )
        ):
            safe.pop("budget_usage", None)
    if "stock_code" in safe and not (
        isinstance(safe["stock_code"], str) and is_safe_ref(safe["stock_code"])
    ):
        safe.pop("stock_code", None)
    for name in ("exit_code", "attempted", "succeeded", "failed", "skipped", "page",
                 "target_page", "candidate_count", "files_confirmed", "attempt", "http_status"):
        value = safe.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            safe.pop(name, None)
    return safe


_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,119}$")


def is_safe_ref(value: Any) -> TypeGuard[str]:
    """True when ``value`` is an opaque, credential/path/command-free token."""
    if not isinstance(value, str) or not _REF_PATTERN.fullmatch(value):
        return False
    if ".." in value or "://" in value:
        return False
    return True


def cninfo_announcement_ref(value: object) -> str | None:
    """Only a provider-native numeric announcement ID leaves the caller wire."""
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        return None
    ref = f"cninfo-ann:{value}"
    return ref if is_safe_ref(ref) else None


def require_word(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty trimmed text")
    if not is_safe_ref(value):
        raise ValueError(f"{name} must be an opaque token without paths or credentials")
    return value


def make_observation(
    *,
    run_id: str,
    attempt_id: str,
    step_id: str,
    check_id: str,
    expected: str,
    actual: str,
    version: str | None = None,
    disposition: str | None = None,
    issue_key: str | None = None,
    evidence_ref: str | None = None,
    parent_step_id: str | None = None,
    details_ref: str | None = None,
    origin_owner: str | None = None,
    terminal_check_id: str | None = None,
    refusal_code: str | None = None,
) -> dict[str, str]:
    """Build and validate one ``feedback-observation/1`` wire object."""
    value: dict[str, str] = {
        "schema_version": SCHEMA_VERSION,
        "owner": OWNER,
        "run_id": require_word("run_id", run_id),
        "attempt_id": require_word("attempt_id", attempt_id),
        "step_id": require_word("step_id", step_id),
        "check_id": require_word("check_id", check_id),
        "expected": require_word("expected", expected),
        "actual": require_word("actual", actual),
    }
    if disposition is not None:
        if disposition not in DISPOSITIONS:
            raise ValueError(f"disposition must be one of {DISPOSITIONS}: {disposition!r}")
        value["disposition"] = disposition
    for name, candidate in (
        ("version", version),
        ("issue_key", issue_key),
        ("evidence_ref", evidence_ref),
        ("parent_step_id", parent_step_id),
        ("details_ref", details_ref),
        ("origin_owner", origin_owner),
        ("terminal_check_id", terminal_check_id),
        ("refusal_code", refusal_code),
    ):
        if candidate is not None:
            value[name] = require_word(name, candidate)
    return value


def classify_candidate_identity(
    candidate: Mapping[str, Any], security_id: str
) -> dict[str, str]:
    """Judge a candidate from its *native* evidence, never from a filename/URL.

    A candidate that claims to be verified without a native ``security_id`` is
    the M3 field-drop signature; a native id for another listing is a distinct
    root cause.  Neither stock codes embedded in ``source_url``/title nor any
    request-side hint may turn a missing id into a verified verdict.
    """
    native = candidate.get("security_id")
    if not isinstance(native, str) or not native.strip():
        return {
            "actual": "missing",
            "disposition": "deviation",
            "issue_key": ISSUE_VERIFIED_ID_MISSING,
        }
    if native != security_id:
        return {
            "actual": "mismatched",
            "disposition": "deviation",
            "issue_key": ISSUE_VERIFIED_ID_MISMATCH,
        }
    if not candidate.get("provider_document_id"):
        return {
            "actual": "missing",
            "disposition": "deviation",
            "issue_key": ISSUE_VERIFIED_ID_MISSING,
        }
    return {"actual": "verified", "disposition": "expected"}


def classify_raw_record(record: Mapping[str, Any], security_id: str) -> dict[str, str]:
    """Judge one CNINFO-shaped row before the adapter filters it.

    An empty secCode and a foreign secCode are legitimate rejects: they are
    recorded with stable words and ``expected`` disposition, never accused of
    being a provider defect.
    """
    sec = record.get("secCode", record.get("sec_code", ""))
    sec = sec.strip() if isinstance(sec, str) else ""
    if not sec:
        actual = "skipped-missing-code"
    elif sec != security_id:
        actual = "skipped-different-stock"
    else:
        actual = "verified"
    return {"actual": actual, "disposition": "expected"}


def request_step_id(action: str, value: Mapping[str, Any] | str) -> str:
    """Bind the sidecar to a request, independently of file, process and key order.

    Real retries get a fresh attempt_id from the caller. Replays of a receipt
    retain the original identity. Never put the input or any locator in the ID.
    """
    if action == "fetch" and isinstance(value, Mapping):
        nested = value.get("adapter_payload_json")
        if isinstance(nested, str):
            try:
                value = {**value, "adapter_payload_json": json.loads(nested)}
            except ValueError:
                pass  # The business decoder owns the invalid input error.
    canonical = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("ascii")).hexdigest()[:24]
    return f"{action}-{digest}"


def observation_identity(observation: Mapping[str, str]) -> str:
    """Canonical key for replay de-duplication (same event => same key)."""
    return json.dumps(observation, ensure_ascii=False, sort_keys=True)


def load_observations(path: Path) -> list[dict[str, str]]:
    """Read a JSONL sidecar; malformed lines are refused, not silently skipped."""
    if not path.exists():
        return []
    rows: list[dict[str, str]] = []
    for lineno, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict) or any(
            field not in value for field in REQUIRED_FIELDS
        ):
            raise ValueError(f"invalid feedback observation at line {lineno}")
        rows.append(value)
    return rows


@dataclass(frozen=True)
class ImportResult:
    added: int = 0
    duplicates: int = 0


def import_observations(
    dest: Path, observations: Iterable[Mapping[str, str]]
) -> ImportResult:
    """Append observations to ``dest`` once; replays add nothing.

    The caller owns ``dest`` and guarantees a single writer per file.
    """
    existing = {observation_identity(row) for row in load_observations(dest)}
    added = duplicates = 0
    lines: list[str] = []
    for observation in observations:
        key = observation_identity(observation)
        if key in existing:
            duplicates += 1
            continue
        existing.add(key)
        lines.append(json.dumps(observation, ensure_ascii=False, sort_keys=True))
        added += 1
    if lines:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as stream:
            for line in lines:
                stream.write(line + "\n")
    return ImportResult(added=added, duplicates=duplicates)


def needs_refetch(observations: Iterable[Mapping[str, str]], *, step_id: str) -> bool:
    """Check for a missing terminal report; true requires native reconciliation.

    A missing result is not permission to refetch, because a worker or a charge
    may have survived loss of its response.
    """
    for observation in observations:
        if observation.get("step_id") != step_id:
            continue
        actual = observation.get("actual")
        if actual not in (None, "started", "unknown"):
            return False
    return True
