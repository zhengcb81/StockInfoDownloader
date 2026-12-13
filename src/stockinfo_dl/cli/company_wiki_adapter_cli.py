"""JSON CLI for isolated company-wiki CNINFO discovery and staged fetch."""

from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import asdict
import json
import os
import sys
from typing import Any, Mapping, Sequence

from ..domain.disclosure_contract import SCHEMA_VERSION
from .adapter_input import argument_parser, decode_candidate, decode_discovery, parse_payload
from .adapter_diagnostics import emit_adapter_failure, resolve_failure_stage, sent_state, unavailable_notice
from ..ports.acquisition_budget import AcquisitionBudgetExceeded, ProviderAcquisitionBudget
from ..adapters.company_wiki_adapter import (
    ADAPTER_NAME, ADAPTER_VERSION, AdapterDiscoveryRequest as AdapterDiscoveryRequest,
    DisclosureCandidate as DisclosureCandidate, StockInfoCompanyWikiAdapter,
)
from ..cli.config import load_config
from ..feedback import observation_contract as fb
from ..feedback.feedback_candidate_capture import capture_missing_identity
from ..feedback.feedback_publish import ENV_DIR, RunReceipt, command_sink, establish_identity, state_root
from ..observability.logger import (
    DiagnosticArgumentParser as DiagnosticArgumentParser, EntryOutcome,
    diagnostic_file_failed as diagnostic_file_failed,
    diagnostic_notice as diagnostic_notice, entry_logging, legacy_cleanup_console, log, machine_logging,
    redact as redact, setup_config_logging,
)
from ..observability.entrypoint import bootstrap
from ..observability.runtime_steps import capture_steps, exception_types, implementation_version


def _build_adapter(config_path: str | None) -> StockInfoCompanyWikiAdapter:
    """Build the pure-API provider runtime.

    Direct callers supplying a path still get config validation. The CLI
    passes None because it already loaded that config for its own diagnostics. No
    ``StockDownloader`` is constructed: that would create the failed-download
    log directory and wire the browser-backed mapping in, neither of which the
    company-wiki discover/fetch runtime needs.
    """
    if config_path is not None:
        load_config(config_path)
    return StockInfoCompanyWikiAdapter(None)


def _cleanup(adapter: StockInfoCompanyWikiAdapter) -> None:
    """Release the legacy downloader when this adapter still carries one.

    A downloader-less adapter (the pure-API runtime, or a test double) must not
    turn into an ``AttributeError`` that masks the original outcome.
    """
    downloader = getattr(adapter, "downloader", None)
    if downloader is not None:
        with legacy_cleanup_console():
            downloader.cleanup()


def _response(**payload: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "adapter": {"name": ADAPTER_NAME, "version": ADAPTER_VERSION},
        **payload,
    }


# Stable error codes shared with company-wiki ``AdapterProcessError``.
# Wraps the downloader via StockInfoCompanyWikiAdapter, so any non-Value
# exception defaults to retryable upstream_unavailable. ValueError /
# TypeError / KeyError are contract-level and never auto-retryable.

# Verification-stage AdapterError codes (post-fetch local checks).


_ENV_ENABLE_FEEDBACK = "SID_ENABLE_FEEDBACK"


def _feedback_opted_in() -> bool:
    """Return True when the caller explicitly opted into per-step feedback/receipts."""
    for name in (fb.ENV_OUT, ENV_DIR, fb.ENV_RUN_ID, fb.ENV_ATTEMPT_ID):
        if os.environ.get(name, "").strip():
            return True
    return os.environ.get(_ENV_ENABLE_FEEDBACK, "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _configure_command_log(config: dict[str, Any], identity: str) -> bool:
    """Open the configured file or the existing SID-owned diagnostic location."""
    try:
        setup_config_logging(
            config, console=False, identity=identity, fallback=state_root() / "logs" / "adapter.log",
        )
    except (OSError, RuntimeError, ValueError):
        log.warning("adapter_log_setup_failed", exc_info=True)
        return False
    return True


def main(argv: Sequence[str] | None = None) -> int:
    bootstrap()
    identity = establish_identity()
    outcome = EntryOutcome()
    with machine_logging(), entry_logging(
        "adapter", identity, implementation_version(), state_root(),
        console=False, notice_on_parser_failure=False, outcome=outcome,
    ) as (logging_available, log_identity):
        return outcome.record(_main(argv, identity, logging_available, log_identity))


def _main(
    argv: Sequence[str] | None, identity: tuple[str, str], logging_available: bool, log_identity: str,
) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="strict")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    opted_in = _feedback_opted_in()
    run = RunReceipt(entry="adapter", version=ADAPTER_VERSION, identity=identity, enabled=opted_in)
    buffered_steps: list[tuple[str, dict[str, Any]]] = []

    def _record_step(step_key: str, details: Mapping[str, Any]) -> None:
        if run.enabled:
            run.checkpoint(step_key, details)
        else:
            buffered_steps.append((step_key, dict(details)))

    def _materialize_run() -> None:
        if not run.enabled:
            run.activate()
            for step_key, details in buffered_steps:
                run.checkpoint(step_key, details)
            buffered_steps.clear()

    try:
        args = argument_parser().parse_args(argv)
    except SystemExit as refusal:
        if refusal.code:
            _materialize_run()
            sink = None
            try:
                sink = command_sink(ADAPTER_VERSION, identity=run.identity)
                action = sink.action(step_id="adapter-arguments", check_id="adapter-request",
                                     expected="parsed")
                action.finish("invalid_arguments", disposition="expected",
                              refusal_code="invalid_arguments",
                              details={"action": "adapter-arguments", "stage": "arguments", "sent": "not_sent"})
                log.warning("adapter_arguments_refused run_id=%s exit_code=%s", sink.run_id, refusal.code,
                            exc_info=True)
            except (OSError, ValueError, TypeError) as exc:
                # The refusal is already reported on the machine channel; a
                # feedback sink that cannot be opened must stay diagnosable
                # instead of disappearing behind a bare ``pass``.
                log.warning("adapter_argument_feedback_unavailable exception_type=%s",
                            type(exc).__name__, exc_info=True)
            run.checkpoint("adapter-entry", {"stage": "arguments", "executed_state": "refused", "sent": "not_sent"})
            unavailable_notice(run, logging_available, sink)
        run.finish({"result": "not_started", "exit_code": refusal.code})
        raise
    _record_step("adapter-entry", {"stage": "config", "executed_state": "loading", "sent": "not_sent"})
    config_failure = None
    try:
        config = load_config(args.config or "config.json", required=args.config is not None)
    except Exception as exc:
        config = None
        config_failure = exc
        # Configuration is rejected for a known reason; record the type here so
        # the later refusal reports that cause instead of a mystery failure.
        log.warning("adapter_config_rejected exception_type=%s", type(exc).__name__, exc_info=True)
    if config is not None:
        logging_available = _configure_command_log(config, log_identity) or logging_available
    # Explicit sidecars keep their format; direct execution uses owner delivery.
    sink = None
    feedback = None

    def _begin_feedback(input_value: dict[str, Any] | str) -> None:
        nonlocal sink, feedback
        try:
            configured_sink = command_sink(ADAPTER_VERSION, identity=run.identity)
            check_id, expected = (
                (fb.CHECK_STAGED_FETCH, "staged") if args.action == "fetch"
                else (fb.CHECK_CANDIDATE_IDENTITY, "verified")
            )
            action = configured_sink.action(
                step_id=fb.request_step_id(args.action, input_value),
                check_id=check_id,
                expected=expected,
            )
            action.begin()
        except (ImportError, OSError, ValueError, RecursionError) as exc:
            log.warning("feedback_setup_failed exception_type=%s", type(exc).__name__, exc_info=True)
        else:
            sink, feedback = configured_sink, action

    def _emit_budget(actual: str, disposition: str) -> None:
        if sink is None or feedback is None or budget is None or not sink.enabled:
            return
        emitted = sink.emit(
            fb.make_observation(
                run_id=sink.run_id,
                attempt_id=sink.attempt_id,
                step_id=feedback.step_id,
                check_id=fb.CHECK_ACQUISITION_BUDGET,
                expected="within_budget",
                actual=actual,
                disposition=disposition,
                version=ADAPTER_VERSION,
            )
        )
        if not emitted:
            log.warning(
                "adapter_budget_observation_not_written run_id=%s step_id=%s actual=%s",
                sink.run_id, feedback.step_id, actual,
            )

    adapter: StockInfoCompanyWikiAdapter | None = None
    budget: ProviderAcquisitionBudget | None = None
    failure: BaseException | None = None
    result: dict[str, Any] | None = None
    # The failing phase, tracked as the request moves through the CLI.  A
    # refusal records which stage rejected it; the payload stage is the
    # default because nothing else has started yet.
    stage = "payload"
    step_id = "adapter-entry"
    observed_dispatch = None

    def transport_step(details: Mapping[str, Any]) -> None:
        nonlocal observed_dispatch
        sent = details.get("sent")
        if sent == "sent" or (sent == "unknown" and observed_dispatch is None):
            observed_dispatch = sent
        _record_step(step_id, details)
        log.debug(
            "adapter_step step_id=%s stage=%s state=%s sent=%s",
            step_id, details.get("stage"), details.get("executed_state"), sent,
        )

    payload_for_feedback: dict[str, Any] | str = "adapter-entry"
    try:
        _record_step("adapter-entry", {"stage": stage, "executed_state": "awaiting_input", "sent": "not_sent"})
        # The configuration decision happens before any payload is read: a
        # malformed payload must never mask the original configuration cause.
        # Narrowing on ``config`` also lets the later request decoding index it.
        if config is None:
            stage = "config"
            raise config_failure or RuntimeError("configuration unavailable")
        raw_input = sys.stdin.read()
        payload_for_feedback = raw_input
        try:
            value = parse_payload(raw_input)
        except ValueError:
            _begin_feedback(raw_input)
            raise
        payload_for_feedback = value
        if opted_in:
            _begin_feedback(value)
        step_id = feedback.step_id if feedback is not None else fb.request_step_id(args.action, value)
        _record_step(step_id, {"stage": stage, "executed_state": "parsed", "sent": "not_sent"})
        if "acquisition_budget" in value:
            stage = "budget"
            budget = ProviderAcquisitionBudget.from_payload(value["acquisition_budget"])
        with redirect_stdout(sys.stderr):
            request: AdapterDiscoveryRequest | None = None
            if args.action == "discover":
                # Request shape is validated first: a malformed request must
                # never construct the provider, its browser, or its network.
                stage = "request"
                # Discovery paging is optional (SID-G03): an absent
                # discovery_max_pages reads the configured window to the end;
                # the legacy browser max_pages cap is untouched.
                page_limit = config["download"].get("discovery_max_pages")
                request = decode_discovery(value, default_max_pages=page_limit)
            stage = "config"
            adapter = _build_adapter(None)
            stage = args.action
            if args.action == "discover":
                assert request is not None
                _record_step(step_id, {"stage": stage, "executed_state": "dispatching",
                                       "security_id": request.stock_code, "mode": request.mode, "sent": "unknown"})
                coverage_report = None
                with capture_steps(transport_step):
                    if hasattr(adapter, "discover_with_coverage"):
                        candidates, coverage_report = (
                            adapter.discover_with_coverage(request)
                            if budget is None
                            else adapter.discover_with_coverage(
                                request, acquisition_budget=budget
                            )
                        )
                    else:
                        candidates = (
                            adapter.discover(request)
                            if budget is None
                            else adapter.discover(request, acquisition_budget=budget)
                        )
                observed_details: dict[str, Any] = {
                    "stage": stage,
                    "executed_state": "observed",
                    "candidate_count": len(candidates),
                    "budget_usage": budget.usage() if budget is not None else None,
                }
                if coverage_report is not None:
                    observed_details["coverage_partial"] = coverage_report.coverage_partial
                    if coverage_report.coverage_reason is not None:
                        observed_details["coverage_reason"] = coverage_report.coverage_reason
                _record_step(step_id, observed_details)
                if coverage_report is not None and coverage_report.coverage_partial:
                    _materialize_run()
                    if feedback is None:
                        _begin_feedback(value)
                published = [item.to_dict() for item in candidates]
                security_id = request.stock_code
                deviations = [
                    (index, verdict)
                    for index, payload in enumerate(published)
                    if (verdict := fb.classify_candidate_identity(payload, security_id))[
                        "disposition"
                    ] == "deviation"
                ]
                if deviations and feedback is None:
                    _materialize_run()
                    _begin_feedback(value)
                if feedback is not None:
                    details: dict[str, Any] = {
                        "action": (
                            "discover_exact"
                            if request.mode == "exact"
                            else "discover_latest"
                        ),
                        "mode": request.mode,
                        "security_id": security_id,
                        "announcement_ids": [
                            item.provider_document_id for item in candidates
                        ],
                        "budget_usage": budget.usage() if budget is not None else None,
                        "source_result": "ok" if candidates else "no_candidates",
                        "retried": False,
                        "reused": False,
                    }
                    if not deviations:
                        first = candidates[0].provider_document_id if candidates else None
                        feedback.finish(
                            "verified" if candidates else "no_candidates",
                            disposition="expected",
                            evidence_ref=fb.cninfo_announcement_ref(first),
                            details=details,
                        )
                    else:
                        index, verdict = deviations[0]
                        details["error_code"] = verdict["actual"]
                        proof = None
                        # One observation covers this discover step. A single
                        # candidate proof cannot close additional deviations.
                        if (
                            len(deviations) == 1
                            and verdict["issue_key"] == fb.ISSUE_VERIFIED_ID_MISSING
                            and sink is not None
                            and sink.path is not None
                        ):
                            try:
                                proof = capture_missing_identity(
                                    sink.path,
                                    {
                                        "owner": fb.OWNER,
                                        "origin_owner": fb.OWNER,
                                        "run_id": sink.run_id,
                                        "attempt_id": sink.attempt_id,
                                        "step_id": feedback.step_id,
                                        "check_id": feedback.check_id,
                                        "version": sink.version,
                                    },
                                    security_id,
                                    published[index],
                                    asdict(candidates[index]),
                                )
                            except (ImportError, OSError, TypeError, ValueError, RecursionError) as exc:
                                log.debug("candidate proof unavailable: %s", type(exc).__name__)
                        feedback.finish(
                            verdict["actual"],
                            disposition="deviation",
                            issue_key=verdict["issue_key"],
                            evidence_ref=proof,
                            details=details,
                        )
                result_payload: dict[str, Any] = {"candidates": published}
                if coverage_report is not None:
                    result_payload["coverage"] = coverage_report.to_dict()
                if budget is not None:
                    result_payload["acquisition_usage"] = budget.usage()
                    # A discovery that stopped because the shared acquisition
                    # budget ran out reports that fact, not a clean within-budget
                    # read — the seen records are still delivered (SID-G03).
                    budget_actual = (
                        "budget_exceeded"
                        if coverage_report is not None
                        and coverage_report.coverage_reason == "budget_exhausted"
                        else "within_budget"
                    )
                    _emit_budget(budget_actual, "expected")
                result = _response(**result_payload)
            else:
                stage = "request"
                if args.staging_dir is None:
                    raise ValueError("--staging-dir is required for fetch")
                raw = value.get("adapter_payload_json")
                if not isinstance(raw, str):
                    raise ValueError("adapter_payload_json is required for fetch")
                decoded = json.loads(raw)
                if not isinstance(decoded, dict):
                    raise ValueError("adapter_payload_json must contain an object")
                candidate = decode_candidate(decoded)
                stage = "fetch"
                _record_step(step_id, {"stage": stage, "executed_state": "dispatching",
                                       "provider_document_id": candidate.provider_document_id, "sent": "unknown"})
                with capture_steps(transport_step):
                    receipt = (
                        adapter.fetch(candidate, args.staging_dir)
                        if budget is None
                        else adapter.fetch(candidate, args.staging_dir, acquisition_budget=budget)
                    )
                _record_step(step_id, {
                    "stage": "staging", "executed_state": "confirmed",
                    "provider_document_id": receipt.provider_document_id,
                    "budget_usage": budget.usage() if budget is not None else None,
                })
                if feedback is not None:
                    document_id = receipt.provider_document_id
                    feedback.finish(
                        "staged",
                        disposition="expected",
                        evidence_ref=fb.cninfo_announcement_ref(document_id),
                        details={
                            "action": "fetch",
                            "security_id": decoded.get("security_id"),
                            "provider_document_id": document_id,
                            "budget_usage": budget.usage() if budget is not None else None,
                            "source_result": "staged",
                            "retried": False,
                            "reused": False,
                        },
                    )
                result_payload = {"receipt": receipt.to_dict()}
                if budget is not None:
                    result_payload["acquisition_usage"] = budget.usage()
                    _emit_budget("within_budget", "expected")
                result = _response(**result_payload)
    except Exception as exc:
        failure = exc
        failure_stage = resolve_failure_stage(exc, stage, args.action)
        sent = sent_state(failure_stage, prior_phase=stage, observed=observed_dispatch)
        _materialize_run()
        if feedback is None:
            _begin_feedback(payload_for_feedback)
        run.checkpoint(feedback.step_id if feedback is not None else "adapter-entry", {
            "stage": failure_stage, "executed_state": "failed", "sent": sent, "cause_types": exception_types(exc),
            "budget_usage": budget.usage() if budget is not None else None,
        })
        log.warning(
            "adapter_failure run_id=%s step_id=%s action=%s phase=%s sent=%s",
            run.identity[0],
            feedback.step_id if feedback is not None else "unbound",
            args.action,
            failure_stage,
            sent,
            exc_info=True,
        )
        if feedback is not None and not feedback.finished:
            code = getattr(exc, "code", None) or getattr(exc, "error_code", None)
            if not isinstance(code, str) or not code or not fb.is_safe_ref(code):
                code = (
                    "budget_exceeded"
                    if isinstance(exc, AcquisitionBudgetExceeded)
                    else type(exc).__name__
                )
            # Same outer code family, but the details distinguish the real
            # nature: failing stage, whether anything went out, and the
            # sanitized exception type chain (F4: 不把性质不同的失败合并).
            justified_refusal = sent == "not_sent" and failure_stage in {"payload", "request"}
            expected = justified_refusal or isinstance(exc, AcquisitionBudgetExceeded)
            feedback.finish(
                code,
                disposition="expected" if expected else "deviation",
                refusal_code="invalid_request" if justified_refusal else "budget_exceeded"
                if isinstance(exc, AcquisitionBudgetExceeded) else None,
                details={
                    "action": args.action,
                    "code_site": "company_wiki_adapter_cli.py:failure-handler",
                    "error_code": code,
                    "retryable": getattr(exc, "retryable", None),
                    "stage": failure_stage,
                    "sent": sent,
                    # Stable cause chain (FB-SID 33): typed code -> outcome
                    # class.  No message text / path / exception repr leaks.
                    "cause_chain": [
                        code,
                        "retryable" if getattr(exc, "retryable", None) else "terminal",
                    ],
                    "cause_types": exception_types(exc),
                    "budget_usage": budget.usage() if budget is not None else None,
                },
            )
            _emit_budget(code, "expected")
    finally:
        # An interrupt before a terminal state must stay unknown, and cleanup
        # must not turn that into a success report.
        if feedback is not None and not feedback.finished:
            feedback.finish("unknown", disposition="unknown")
        # Cleanup can log; it must happen *before* the protocol document so the
        # documented "last stderr line is the JSON" contract keeps holding.  A
        # cleanup failure must not swallow the original outcome.
        if adapter is not None:
            try:
                with redirect_stdout(sys.stderr):
                    _cleanup(adapter)
            except Exception:  # pragma: no cover - defensive
                log.warning("adapter cleanup failed", exc_info=True)
    if failure is not None:
        run.finish({"result": "failed", "exit_code": 1})
        unavailable_notice(run, logging_available, sink)
        return emit_adapter_failure(failure, budget)
    if result is None:  # pragma: no cover - defensive
        _materialize_run()
        run.finish({"result": "failed", "exit_code": 1})
        unavailable_notice(run, logging_available, sink)
        return emit_adapter_failure(RuntimeError("provider produced no result"), budget)
    log.info("adapter_finished action=%s exit_code=0", args.action)
    run.finish({"result": "completed", "exit_code": 0})
    unavailable_notice(run, logging_available, sink)
    sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
