"""Compatibility import for the owned feedback.feedback_action_contract interface."""

from .stockinfo_dl.feedback.feedback_action_contract import (
    ACTIONS,
    OWNER,
    TypeGuard,
    digest,
    is_action_id,
    parse_action_request,
    unique_members,
)
__all__ = [
    "ACTIONS",
    "OWNER",
    "TypeGuard",
    "digest",
    "is_action_id",
    "parse_action_request",
    "unique_members",
]

