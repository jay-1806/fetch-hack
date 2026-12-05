"""Persistent spending limits and reservations for Jira issues."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    issue TEXT PRIMARY KEY,
    limit_cents INTEGER NOT NULL CHECK (limit_cents > 0)
);
CREATE TABLE IF NOT EXISTS reservations (
    issue TEXT NOT NULL REFERENCES tickets(issue),
    operation TEXT NOT NULL,
    reserved_cents INTEGER NOT NULL CHECK (reserved_cents > 0),
    actual_cents INTEGER CHECK (actual_cents >= 0),
    PRIMARY KEY (issue, operation)
);
"""


class BudgetError(ValueError):
    pass


class BudgetLedger:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _issue_key(issue: str) -> str:
        key = issue.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", key, flags=re.ASCII):
            raise BudgetError("Expected a Jira issue key, such as OPS-42.")
        return key

    @staticmethod
    def _status(db: sqlite3.Connection, issue: str) -> dict[str, str | int]:
        row = db.execute(
            """
            SELECT limit_cents,
                   COALESCE(SUM(actual_cents), 0),
                   COALESCE(SUM(CASE WHEN actual_cents IS NULL
                                     THEN reserved_cents ELSE 0 END), 0)
            FROM tickets LEFT JOIN reservations USING (issue)
            WHERE issue = ?
            GROUP BY tickets.issue
            """,
            (issue,),
        ).fetchone()
        if row is None:
            raise BudgetError(f"Set a budget for {issue} first.")
        limit, spent, reserved = row
        return {
            "issue": issue,
            "limit_cents": limit,
            "spent_cents": spent,
            "reserved_cents": reserved,
            "available_cents": limit - spent - reserved,
        }

    def status(self, issue: str) -> dict[str, str | int]:
        with self._transaction() as db:
            return self._status(db, self._issue_key(issue))

    def set_limit(self, issue: str, cents: int) -> dict[str, str | int]:
        issue = self._issue_key(issue)
        if cents <= 0:
            raise BudgetError("The budget must be positive.")
        with self._transaction() as db:
            db.execute(
                """
                INSERT INTO tickets (issue, limit_cents) VALUES (?, ?)
                ON CONFLICT(issue) DO UPDATE SET limit_cents = excluded.limit_cents
                """,
                (issue, cents),
            )
            status = self._status(db, issue)
            if status["available_cents"] < 0:
                raise BudgetError("The budget cannot be lower than spent and reserved costs.")
            return status

    def reserve(self, issue: str, operation: str, cents: int) -> dict[str, str | int]:
        issue = self._issue_key(issue)
        if not operation.strip() or cents <= 0:
            raise BudgetError("Provide an operation ID and a positive reservation.")
        with self._transaction() as db:
            status = self._status(db, issue)
            existing = db.execute(
                "SELECT reserved_cents, actual_cents FROM reservations WHERE issue = ? AND operation = ?",
                (issue, operation),
            ).fetchone()
            if existing is not None:
                reserved, actual = existing
                if reserved != cents:
                    raise BudgetError("This operation ID already has a different reservation.")
                return {**status, "reservation": "settled" if actual is not None else "existing"}
            if status["available_cents"] < cents:
                raise BudgetError(f"{issue} has {status['available_cents']} cents available.")
            db.execute(
                "INSERT INTO reservations (issue, operation, reserved_cents) VALUES (?, ?, ?)",
                (issue, operation, cents),
            )
            return {**self._status(db, issue), "reservation": "created"}

    def settle(self, issue: str, operation: str, cents: int) -> dict[str, str | int]:
        issue = self._issue_key(issue)
        if cents < 0:
            raise BudgetError("Actual cost must be zero or more.")
        with self._transaction() as db:
            row = db.execute(
                "SELECT actual_cents FROM reservations WHERE issue = ? AND operation = ?",
                (issue, operation),
            ).fetchone()
            if row is None:
                raise BudgetError(f"No reservation for {issue} operation {operation}.")
            if row[0] is not None and row[0] != cents:
                raise BudgetError("This operation has already settled at a different cost.")
            db.execute(
                "UPDATE reservations SET actual_cents = ? WHERE issue = ? AND operation = ?",
                (cents, issue, operation),
            )
            return self._status(db, issue)
