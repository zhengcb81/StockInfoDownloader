"""Own durable feedback issue cards."""

from __future__ import annotations

from ..domain.atomic_io import atomic_text
from .observation_contract import is_safe_ref
from pathlib import Path
from typing import Any
from typing import Mapping
import json
import re


_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9]+")


class IssueLedger:
    """One judged root cause = one in-repo issue card, idempotent on replay."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _card_path(self, issue_key: str) -> Path:
        slug = _SLUG_PATTERN.sub("-", issue_key).strip("-") or "unclassified"
        return self.directory / f"{slug}.json"

    def record(
        self,
        observation: Mapping[str, str],
        *,
        recovery_condition: str | None = None,
    ) -> bool:
        """Attach a run to the card for its ``issue_key``; True if anything changed.

        ``recovery_condition`` is for temporary external conditions (FB-SID 37:
        "临时外部条件写恢复条件").  It is a stable, opaque token -- never raw
        exception text, a path or a command -- and is stored once on the card;
        a later run without one never clears it.
        """
        if observation.get("disposition") != "deviation":
            return False
        issue_key = observation.get("issue_key")
        if not issue_key or not is_safe_ref(issue_key):
            return False
        if recovery_condition is not None and not is_safe_ref(recovery_condition):
            raise ValueError("recovery_condition must be a safe opaque token")
        path = self._card_path(issue_key)
        card: dict[str, Any]
        if path.exists():
            card = json.loads(path.read_text(encoding="utf-8"))
        else:
            card = {"issue_key": issue_key, "runs": []}
        if recovery_condition is not None and not card.get("recovery_condition"):
            card["recovery_condition"] = recovery_condition
        entry = {
            "run_id": observation.get("run_id"),
            "attempt_id": observation.get("attempt_id"),
            "step_id": observation.get("step_id"),
            "check_id": observation.get("check_id"),
            "actual": observation.get("actual"),
            "evidence_ref": observation.get("evidence_ref"),
            "version": observation.get("version"),
            "details_ref": observation.get("details_ref"),
        }
        if entry in card["runs"]:
            return False
        card["runs"].append(entry)  # first evidence is never overwritten
        payload = json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        with atomic_text(path) as stream:
            stream.write(payload)
        return True

    def cards(self) -> list[dict[str, Any]]:
        if not self.directory.exists():
            return []
        return [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(self.directory.glob("*.json"))
        ]
