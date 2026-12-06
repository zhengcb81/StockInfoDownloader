"""Public F4 owner commands for SID candidate projection and old job lookup."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any, Iterable

from ..feedback.feedback_action_contract import ACTIONS, is_action_id, parse_action_request, unique_members
from ..feedback.feedback_action_ledger import ActionLedger, ActionLedgerError, ActionLedgerTransaction, ActionReceipt
from ..feedback.feedback_candidate_capture import CAPTURE, CAPTURE_DIR, CAPTURE_REF, IDENTITY, canonical_bytes, digest, repaired_candidate
from ..feedback.feedback_files import native_path
from ..feedback.feedback_publish import establish_identity, state_root
from ..observability.logger import DiagnosticArgumentParser, EntryOutcome, diagnostic_file_failed, diagnostic_notice, entry_logging, log, machine_logging
from ..observability.entrypoint import bootstrap
from ..observability.runtime_steps import implementation_version
from ..feedback.feedback_observation import CHECK_CANDIDATE_IDENTITY, CHECK_ORDINARY_TASK, CHECK_RUN_SETTLEMENT, CHECK_STAGED_FETCH, ISSUE_VERIFIED_ID_MISSING, OWNER, SCHEMA_VERSION

PUBLICATION = "sid-candidate-publication/1"
TERMINALS = {CHECK_CANDIDATE_IDENTITY, CHECK_STAGED_FETCH, CHECK_ORDINARY_TASK, CHECK_RUN_SETTLEMENT}
# ``no_tasks`` (F4-SID-START-INPUT): an explicit empty work list.  Nothing
# started and nothing was sent, so the job is a legitimate success at zero cost.
SUCCEEDED = {"verified", "no_candidates", "staged", "missing", "mismatched", "completed", "all_completed", "no_tasks"}


def _occurrence(row: object) -> str | None:
    if not isinstance(row, dict) or not all(
        isinstance(row.get(key), str) and row[key] for key in (*IDENTITY, "version")
    ):
        return None
    if (
        row["owner"] != OWNER
        or row["origin_owner"] != OWNER
        or row.get("schema_version") != SCHEMA_VERSION
    ):
        return None
    return digest([row[key] for key in IDENTITY])


def _rows(paths: Iterable[Path]) -> Iterable[tuple[Path, dict]]:
    for path in paths:
        try:
            with native_path(path).open("rb") as source:
                for line in source:
                    try:
                        row = json.loads(line, object_pairs_hook=unique_members)
                    except (ValueError, RecursionError):
                        log.warning("SID observation row could not be decoded", exc_info=True)
                        continue
                    if isinstance(row, dict):
                        yield path, {"origin_owner": row.get("owner"), **row}
        except FileNotFoundError:
            continue
        except OSError:
            log.warning("SID observation is unreadable", exc_info=True)


def _version(publication: dict) -> str:
    return f"{PUBLICATION}/{digest(publication)}"


class OwnerRuntime:
    def __init__(
        self,
        db: Path,
        sidecars: list[Path],
        sidecar_dir: Path | list[Path] | None,
        capture_dir: Path | None,
    ):
        self._ledger = ActionLedger(db)
        self.sidecars = sidecars
        self.sidecar_dirs = [sidecar_dir] if isinstance(sidecar_dir, Path) else sidecar_dir or []
        self.capture_dir = capture_dir

    def _scope(self, row: dict) -> tuple[Path | None, list[tuple[Path, dict]]]:
        paths = set(self.sidecars)
        for directory in self.sidecar_dirs:
            paths.update(
                path
                for path in native_path(directory).glob("*.jsonl")
                if not path.name.endswith(".details.jsonl")
            )
        identity = tuple(row[name] for name in (*IDENTITY[:-1], "version"))
        original = None
        siblings = []
        for path, item in _rows(sorted(paths)):
            if (
                tuple(item.get(name) for name in (*IDENTITY[:-1], "version"))
                != identity
            ):
                continue
            if item.get("schema_version") != SCHEMA_VERSION:
                continue
            if item.get("check_id") == row["check_id"]:
                if item != row:
                    return None, []
                original = path
            siblings.append((path, item))
        return original, siblings

    def _projection(
        self, occurrence: str, row: dict, path: Path
    ) -> tuple[dict | None, str | None]:
        ref = row.get("evidence_ref")
        proof = (
            ref.removeprefix(CAPTURE_REF)
            if isinstance(ref, str) and ref.startswith(CAPTURE_REF)
            else None
        )
        if not is_action_id(proof):
            return None, None
        capture_dir = (
            self.capture_dir
            if self.capture_dir is not None
            else path.parent / CAPTURE_DIR
        )
        try:
            capture = json.loads(
                native_path(capture_dir / f"{proof}.json").read_bytes(), object_pairs_hook=unique_members
            )
            if (
                not isinstance(capture, dict)
                or capture.get("schema_version") != CAPTURE
                or capture.get("occurrence_id") != occurrence
                or capture.get("version") != row.get("version")
                or digest(capture) != proof
            ):
                return None, None
            candidate = repaired_candidate(capture)
        except (OSError, ValueError, RecursionError):
            log.warning("SID captured proof is unreadable", exc_info=True)
            return None, None
        if candidate is None:
            return None, None
        return {
            "schema_version": PUBLICATION,
            "occurrence_id": occurrence,
            "candidate": candidate,
            "original_capture_sha256": proof,
            "original_source_version": row["version"],
        }, proof

    def _triage(self, body: dict) -> dict:
        row = body.get("observation")
        if not isinstance(row, dict):
            return {"decision": "needs_evidence"}
        occurrence = _occurrence(row)
        if occurrence is None or occurrence != body.get("occurrence_id"):
            return {"decision": "needs_evidence"}
        original, _ = self._scope(row)
        if original is None:
            return {"decision": "needs_evidence"}
        if row.get("disposition") == "expected":
            result: dict[str, Any] = {"decision": "expected"}
            if row.get("refusal_code"):
                result["gate_review"] = {
                    "decision": "retain",
                    "reason": "The original outcome comes from a local argument, request, or budget refusal.",
                    "evidence_ref": row.get("evidence_ref") or f"sid-occurrence:{occurrence}",
                }
            return result
        if (
            row.get("check_id") != CHECK_CANDIDATE_IDENTITY
            or row.get("actual") != "missing"
            or row.get("disposition") != "deviation"
            or row.get("issue_key") != ISSUE_VERIFIED_ID_MISSING
        ):
            return {"decision": "needs_evidence"}
        publication, proof = self._projection(occurrence, row, original)
        if publication is None:
            return {"decision": "needs_evidence"}
        return {
            "decision": "repair",
            "issue_ref": f"{PUBLICATION}/{occurrence}",
            "generation": proof,
        }

    def _repair(
        self, transaction: ActionLedgerTransaction, key: str, body: dict
    ) -> tuple[dict | None, dict | None]:
        issue = body.get("issue_ref")
        prefix = PUBLICATION + "/"
        occurrence = (
            issue.removeprefix(prefix)
            if isinstance(issue, str) and issue.startswith(prefix)
            else None
        )
        if not is_action_id(occurrence):
            return None, None
        triage = transaction.get(digest(["triage", OWNER, occurrence]))
        if (
            not triage
            or triage.result.get("issue_ref") != issue
            or triage.result.get("generation") != body.get("generation")
        ):
            return None, None
        original = triage.request["payload"]["observation"]
        path, _ = self._scope(original)
        publication, proof = (
            self._projection(occurrence, original, path) if path else (None, None)
        )
        if publication is None or proof != body["generation"]:
            return None, None
        return {
            "fixed_version": _version(publication),
            "evidence_ref": f"{PUBLICATION}/{key}",
        }, publication

    def _replay(self, transaction: ActionLedgerTransaction, body: dict) -> dict | None:
        row = body.get("observation")
        if not isinstance(row, dict):
            return None
        occurrence = _occurrence(row)
        issue, version = body.get("issue_ref"), body.get("fixed_version")
        if (
            occurrence is None
            or occurrence != body.get("occurrence_id")
            or issue != f"{PUBLICATION}/{occurrence}"
            or body.get("issue_owner") != OWNER
            or body.get("acquisition") != "reuse_only"
            or body.get("original_occurrence_id")
            != row.get("original_occurrence_id", occurrence)
        ):
            return None
        triage = transaction.get(digest(["triage", OWNER, occurrence]))
        if not triage or triage.request["payload"].get("observation") != row:
            return None
        repair = transaction.get(digest(["repair", OWNER, issue, triage.result.get("generation")]))
        if not repair or repair.result.get("fixed_version") != version:
            return None
        path, _ = self._scope(row)
        projection, _ = (
            self._projection(occurrence, row, path) if path else (None, None)
        )
        if projection is None:
            return None
        publication = repair.publication
        verified = publication == projection and version == _version(projection)
        return {
            "verdict": "verified" if verified else "regressed",
            "verified_version": version,
            "evidence_ref": repair.result["evidence_ref"],
        }

    def _report(self, transaction: ActionLedgerTransaction, body: dict) -> dict | None:
        prior = transaction.get(
            digest(
                [
                    "replay",
                    OWNER,
                    body.get("occurrence_id"),
                    OWNER,
                    body.get("issue_ref"),
                    body.get("fixed_version"),
                ]
            ),
        )
        verdict = body.get("verdict")
        if (
            not prior
            or body.get("origin_owner") != OWNER
            or verdict not in ("verified", "regressed")
        ):
            return None
        result = prior.result
        if (
            result.get("verdict") != verdict
            or result.get("verified_version") != body.get("fixed_version")
            or result.get("evidence_ref") != body.get("evidence_ref")
            or prior.request["payload"].get("original_occurrence_id")
            != body.get("original_occurrence_id")
        ):
            return None
        return {"recorded": True}

    def _reconcile(self, body: dict) -> dict:
        row = body.get("observation")
        if not isinstance(row, dict):
            return {"state": "unknown"}
        occurrence = _occurrence(row)
        if occurrence is None or occurrence != body.get("occurrence_id"):
            return {"state": "unknown"}
        original, siblings = self._scope(row)
        if original is None:
            return {"state": "unknown"}
        specified = row.get("terminal_check_id")
        terminal_checks = {specified} if specified else TERMINALS | {"adapter-request"}
        seen = {
            digest(item): (path, item) for path, item in siblings if item.get("check_id") in terminal_checks
        }
        status = "unconfirmed"
        known_not_sent = False
        if len(seen) == 1:
            path, terminal = next(iter(seen.values()))
            if terminal.get("actual") not in (None, "unknown", "started"):
                status = "succeeded" if terminal["actual"] in SUCCEEDED else "failed"
                ref = terminal.get("details_ref")
                if ref:
                    explicit_details = Path(str(path) + ".details.jsonl")
                    native_details = path.with_suffix(".details.jsonl")
                    matches = [
                        item for _, item in _rows([explicit_details, native_details])
                        if item.get("details_ref") == ref
                    ]
                    # A sidecar might contain diagnostics from more than one check. Only
                    # a single explicit, original not-sent report proves zero work.
                    known_not_sent = len(matches) == 1 and matches[0].get("sent") == "not_sent"
        return {
            "state": "done",
            "result": {
                "status": "known" if known_not_sent else "cost_unknown",
                "cost_state": "not_applicable" if known_not_sent else "unknown",
                "job_status": status,
                "evidence_ref": row.get("evidence_ref")
                or f"sid-occurrence:{occurrence}",
            },
        }

    def apply(self, action: str, value: dict) -> dict:
        key, body = parse_action_request(action, value)
        if action == "reconcile":
            return self._reconcile(body)
        with self._ledger.transaction() as transaction:
            prior = transaction.get(key)
            if prior is not None:
                if prior.request != value:
                    raise ValueError("conflicting action request")
                return {"result": prior.result}
            publication = None
            # Repair and replay can decline with ``None``; triage and report
            # always answer, so the union is declared once here.
            result: dict | None
            if action == "triage":
                result = self._triage(body)
            elif action == "repair":
                result, publication = self._repair(transaction, key, body)
            elif action == "replay":
                result = self._replay(transaction, body)
            else:
                result = self._report(transaction, body)
            if result is None:
                return {"state": "unknown"}
            transaction.add(ActionReceipt(value, result, publication))
            return {"result": result}

    def read(self, action: str, key: str) -> dict:
        if not is_action_id(key):
            raise ValueError("invalid action id")
        saved = self._ledger.read(key)
        if saved is None:
            return {}
        if action == "get-action":
            return {"receipt": {"request": saved.request, "result": saved.result}}
        publication = saved.publication
        if publication is None:
            return {}
        if _version(publication) != saved.result.get("fixed_version"):
            raise ValueError("publication checksum mismatch")
        return {"publication": publication}


def main(argv=None) -> int:
    bootstrap()
    identity = establish_identity()
    outcome = EntryOutcome()
    with machine_logging(), entry_logging("feedback-owner", identity, implementation_version(), state_root(),
                                          console=False, outcome=outcome) as (logging_available, _):
        return outcome.record(_main(argv, identity, logging_available))


def _main(argv, identity: tuple[str, str], logging_available: bool) -> int:
    parser = DiagnosticArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--sidecar", action="append", type=Path, default=[])
    parser.add_argument("--sidecar-dir", action="append", type=Path, default=[])
    parser.add_argument("--capture-dir", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    for action in (*ACTIONS, "reconcile"):
        sub.add_parser(action)
    for action in ("get-action", "get-publication"):
        sub.add_parser(action).add_argument("action_id")
    args = parser.parse_args(argv)
    log.info("entry_dispatch command=%s", args.command)
    try:
        runtime = OwnerRuntime(args.db, args.sidecar, args.sidecar_dir, args.capture_dir)
        if args.command in ("get-action", "get-publication"):
            result = runtime.read(args.command, args.action_id)
        else:
            value = json.load(sys.stdin, object_pairs_hook=unique_members)
            if not isinstance(value, dict):
                raise ValueError("action object required")
            result = runtime.apply(args.command, value)
        print(canonical_bytes(result).decode("ascii"))  # protocol-stdout: the one JSON result
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ActionLedgerError):
        log.error("entry_failed stage=feedback-action command=%s", args.command, exc_info=True)
        if not logging_available or diagnostic_file_failed():
            diagnostic_notice(identity)
        sys.stderr.write('{"error":"sid_feedback_action_rejected"}\n')
        return 2
    log.info("entry_finished command=%s exit_code=0", args.command)
    if not logging_available or diagnostic_file_failed():
        diagnostic_notice(identity)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
