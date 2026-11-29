"""Own the native SQLite action receipts and their original request bindings."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3

from ..feedback.feedback_action_contract import ACTIONS, parse_action_request, unique_members
from ..feedback.feedback_candidate_capture import canonical_bytes


class ActionLedgerError(RuntimeError):
    """A native action ledger could not return its original retained receipt."""


@dataclass(frozen=True)
class ActionReceipt:
    request: dict
    result: dict
    publication: dict | None = None


def _bound_receipt(raw: str, action_id: str) -> ActionReceipt:
    try:
        value = json.loads(raw, object_pairs_hook=unique_members)
        request, result = value["request"], value["result"]
        publication = value.get("publication")
        if not isinstance(request, dict) or not isinstance(result, dict):
            raise ValueError("invalid retained receipt facts")
        if publication is not None and not isinstance(publication, dict):
            raise ValueError("invalid retained publication")
        kind = request.get("kind")
        if kind not in ACTIONS:
            raise ValueError("invalid retained action kind")
        original_id, _ = parse_action_request(kind, request)
        if original_id != action_id:
            raise ValueError("retained request belongs to a different action")
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        raise ActionLedgerError("retained action receipt is invalid") from error
    return ActionReceipt(request, result, publication)


def _read_receipt(connection: sqlite3.Connection, action_id: str) -> ActionReceipt | None:
    row = connection.execute(
        "SELECT receipt FROM actions WHERE action_id = ?", (action_id,)
    ).fetchone()
    return _bound_receipt(row[0], action_id) if row else None


class ActionLedgerTransaction:
    """Use typed receipt operations inside the original writer transaction."""

    __slots__ = ("__connection",)

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.__connection = connection

    def get(self, action_id: str) -> ActionReceipt | None:
        return _read_receipt(self.__connection, action_id)

    def add(self, receipt: ActionReceipt) -> None:
        value = {"request": receipt.request, "result": receipt.result}
        if receipt.publication is not None:
            value["publication"] = receipt.publication
        self.__connection.execute(
            "INSERT INTO actions VALUES (?, ?)",
            (receipt.request["action_id"], canonical_bytes(value).decode("ascii")),
        )


class ActionLedger:
    """Keep cold reads read-only and transaction control at the storage owner."""

    __slots__ = ("__path",)

    def __init__(self, path: Path) -> None:
        self.__path = path

    def read(self, action_id: str) -> ActionReceipt | None:
        if not self.__path.is_file():
            return None
        try:
            with closing(sqlite3.connect(self.__path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                return _read_receipt(connection, action_id)
        except sqlite3.Error as error:
            raise ActionLedgerError("could not read the original action ledger") from error

    @contextmanager
    def transaction(self) -> Iterator[ActionLedgerTransaction]:
        self.__path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self.__path, timeout=20)) as connection, connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS actions (action_id TEXT PRIMARY KEY, receipt TEXT NOT NULL)"
                )
                connection.execute("BEGIN IMMEDIATE")
                yield ActionLedgerTransaction(connection)
        except sqlite3.Error as error:
            raise ActionLedgerError("could not write the original action ledger") from error
