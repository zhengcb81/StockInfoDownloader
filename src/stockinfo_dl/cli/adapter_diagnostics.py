"""Bind CNINFO command failures to their original request and observed stage."""

import json
import sys
from typing import Any

from ..domain.disclosure_contract import ADAPTER_NAME, ADAPTER_VERSION, SCHEMA_VERSION
from ..ports.acquisition_budget import AcquisitionBudgetExceeded, ProviderAcquisitionBudget

from ..feedback.feedback_publish import RunReceipt
from ..observability.logger import diagnostic_file_failed, diagnostic_notice, log, redact
from ..observability.runtime_steps import exception_types


_NON_RETRYABLE_TYPES = (
    "ValueError",
    "TypeError",
    "KeyError",
    "AcquisitionBudgetExceeded",
)


_VERIFICATION_CODES = {"staging_escape", "content_too_small", "pdf_magic_invalid"}


def resolve_failure_stage(exc: BaseException, tracked: str, action: str) -> str:
    """Map the failing phase to one stable stage token.

    The tracked token already covers the CLI's own phases (payload, request,
    config, budget).  Inside the adapter phase the exception itself decides:
    provider-reported codes are transport/identity, local fetch errors are
    staging, post-fetch checks are verification.  Distinct failure natures
    keep distinct stages even when the outer code stays upstream_unavailable.
    """
    if tracked not in ("discover", "fetch"):
        return tracked
    if isinstance(exc, AcquisitionBudgetExceeded):
        return "budget"
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        if code in _VERIFICATION_CODES:
            return "verification"
        if code == "org_id_unresolved":
            return "identity"
        if code == "candidate_missing_transport":
            return "request"
        return "transport"
    if isinstance(exc, OSError):
        return "staging" if action == "fetch" else "transport"
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return "request"
    return "transport"

def sent_state(stage: str, *, prior_phase: str, observed: str | None) -> str:
    """Whether anything actually went out for this failure.

    Only a refusal before any provider interaction is known-not-sent.  A raw
    ``OSError`` inside ``fetch`` can be a pre-send staging setup failure *or*
    a post-response local write failure (part file, replace, stat), so the
    staging stage can never claim known-not-sent — it stays unknown.  A failed
    transport attempt may or may not have reached the provider; post-fetch
    checks mean a real response arrived.
    """
    if observed is not None:
        return observed
    if prior_phase in ("payload", "request", "config", "budget"):
        return "not_sent"
    if stage == "verification":
        return "sent"
    return "unknown"

def emit_adapter_failure(
    exc: BaseException,
    budget: ProviderAcquisitionBudget | None = None,
) -> int:
    """Emit the structured 1.0 failure JSON on stderr and return nonzero exit.

    The shape intentionally mirrors the success response schema for
    schema_version / status / adapter fields; ``error`` carries a stable
    ``code`` + ``retryable`` so the company-wiki side can degrade safely
    when parsing legacy/unknown stderr.
    """
    exc_type = type(exc).__name__
    # Typed adapter/transport errors carry their stable identity; prefer it
    # over message sniffing.  ``None`` keeps the historical classification.
    typed_code = getattr(exc, "code", None)
    if typed_code is None:
        typed_code = getattr(exc, "error_code", None)
    typed_retryable = getattr(exc, "retryable", None)
    retryable = (
        typed_retryable
        if isinstance(typed_retryable, bool)
        else exc_type not in _NON_RETRYABLE_TYPES
    )
    error: dict[str, Any] = {
        "code": (
            typed_code
            if isinstance(typed_code, str) and typed_code
            else (
                "budget_exceeded"
                if isinstance(exc, AcquisitionBudgetExceeded)
                else "upstream_unavailable"
            )
        ),
        "type": exc_type,
        "message": redact(str(exc)),
        "retryable": retryable,
    }
    if budget is not None:
        error["acquisition_usage"] = budget.usage()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "adapter": {"name": ADAPTER_NAME, "version": ADAPTER_VERSION},
        "error": error,
    }
    sys.stderr.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return 1

def unavailable_notice(run: RunReceipt, logging_available: bool, sink) -> None:
    if ((not logging_available or diagnostic_file_failed()) and not run.available
            and (sink is None or sink.write_failures)):
        diagnostic_notice(run.identity)
