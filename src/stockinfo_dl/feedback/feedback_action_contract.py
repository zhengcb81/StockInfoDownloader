"""Original SID feedback-action envelope and identity rules."""

from __future__ import annotations

import re
from typing import Any, TypeGuard

from ..feedback.feedback_candidate_capture import digest
from ..feedback.feedback_observation import OWNER


ACTIONS = ("triage", "repair", "replay", "report")
_ACTION_ID = re.compile(r"[0-9a-f]{64}")


def is_action_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _ACTION_ID.fullmatch(value) is not None


def unique_members(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def parse_action_request(action: str, value: dict) -> tuple[str, dict]:
    key, body = value.get("action_id"), value.get("payload")
    method = "lookup" if action == "reconcile" else "submit"
    if (
        value.get("schema_version") != "feedback-action/1"
        or value.get("owner") != OWNER
        or value.get("kind") != action
        or value.get("method") != method
        or not is_action_id(key)
        or not isinstance(body, dict)
        or value.get("request_digest") != digest([OWNER, action, key, body])
    ):
        raise ValueError("invalid action envelope")
    if action in {"triage", "reconcile"}:
        scope = [body.get("occurrence_id")]
    elif action == "repair":
        scope = [body.get("issue_ref"), body.get("generation")]
    else:
        scope = [
            body.get("occurrence_id"),
            OWNER,
            body.get("issue_ref"),
            body.get("fixed_version"),
        ]
        if action == "report":
            scope.append(body.get("verdict"))
    if digest([action, OWNER, *scope]) != key:
        raise ValueError("invalid action scope")
    return key, body
