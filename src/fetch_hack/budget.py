"""Persistent spending limits and reservations for Jira issues."""

import re
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

NANOS_PER_CENT = 10_000_000
MAX_NANOS = 2**63 - 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    issue TEXT PRIMARY KEY,
    limit_nanos INTEGER NOT NULL CHECK (limit_nanos > 0)
);
CREATE TABLE IF NOT EXISTS reservations (
    issue TEXT NOT NULL REFERENCES tickets(issue),
    operation TEXT NOT NULL,
    reserved_nanos INTEGER NOT NULL CHECK (reserved_nanos > 0),
    actual_nanos INTEGER CHECK (actual_nanos >= 0),
    PRIMARY KEY (issue, operation)
);
"""


class BudgetStatus(TypedDict):
    issue: str
    limit_cents: int
    spent_cents: int
    reserved_cents: int
    available_cents: int
    limit_nanos: int
    spent_nanos: int
    reserved_nanos: int
    available_nanos: int
    reservation: NotRequired[Literal["created", "existing", "settled"]]


class BudgetError(ValueError):
    pass


class BudgetLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._local = threading.local()
        self._open: list[sqlite3.Connection] = []

    def __del__(self) -> None:
        for db in getattr(self, "_open", []):
            db.close()

    def _connection(self) -> sqlite3.Connection:
        db = getattr(self._local, "db", None)
        if db is None:
            # A Guardian run makes hundreds of small writes. On slow cloud disks, a disk sync per
            # commit (default journal) or a log checkpoint per closed connection made each write
            # cost tens of milliseconds, so each thread keeps one connection open and uses the
            # write-ahead log.
            db = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = NORMAL")
            self._local.db = db
            self._open.append(db)
        return db

    @contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection]:
        db = self._connection()
        db.execute("BEGIN IMMEDIATE")
        with db:
            if not db.execute("PRAGMA user_version").fetchone()[0]:
                for statement in SCHEMA.strip().rstrip(";").split(";"):
                    db.execute(statement)
                self._upgrade_cents(db)
                db.execute("PRAGMA user_version = 1")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                db.execute("""
                    CREATE UNIQUE INDEX acp_operation ON reservations(operation)
                    WHERE operation GLOB 'acp:*'
                """)
                db.execute("PRAGMA user_version = 2")
            yield db

    @staticmethod
    def _upgrade_cents(db: sqlite3.Connection) -> None:
        columns = {row[1] for row in db.execute("PRAGMA table_info(tickets)")}
        if "limit_cents" not in columns:
            return
        for table, column in (
            ("tickets", "limit"),
            ("reservations", "reserved"),
            ("reservations", "actual"),
        ):
            old, new = f"{column}_cents", f"{column}_nanos"
            # SQLite otherwise promotes overflowing integer multiplication to REAL.
            if db.execute(
                f"SELECT 1 FROM {table} WHERE {old} > ? LIMIT 1",
                (MAX_NANOS // NANOS_PER_CENT,),
            ).fetchone():
                raise BudgetError("The existing ledger has an amount outside the nanodollar range.")
            db.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {new}")
            db.execute(f"UPDATE {table} SET {new} = {new} * ?", (NANOS_PER_CENT,))

    @staticmethod
    def _issue_key(issue: str) -> str:
        key = issue.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", key, flags=re.ASCII):
            raise BudgetError("Expected a Jira issue key, such as OPS-42.")
        return key

    @staticmethod
    def _status(db: sqlite3.Connection, issue: str) -> BudgetStatus:
        row = db.execute(
            """
            SELECT limit_nanos,
                   COALESCE(SUM(actual_nanos), 0),
                   COALESCE(SUM(CASE WHEN actual_nanos IS NULL
                                     THEN reserved_nanos ELSE 0 END), 0)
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
            "limit_cents": limit // NANOS_PER_CENT,
            "spent_cents": spent // NANOS_PER_CENT,
            "reserved_cents": reserved // NANOS_PER_CENT,
            "available_cents": (limit - spent - reserved) // NANOS_PER_CENT,
            "limit_nanos": limit,
            "spent_nanos": spent,
            "reserved_nanos": reserved,
            "available_nanos": limit - spent - reserved,
        }

    def status(self, issue: str) -> BudgetStatus:
        with self._transaction() as db:
            return self._status(db, self._issue_key(issue))

    def set_limit(self, issue: str, cents: int) -> BudgetStatus:
        return self.set_limit_nanos(issue, cents * NANOS_PER_CENT)

    def set_limit_nanos(self, issue: str, nanos: int) -> BudgetStatus:
        issue = self._issue_key(issue)
        if not 0 < nanos <= MAX_NANOS:
            raise BudgetError("The budget must be positive.")
        with self._transaction() as db:
            db.execute(
                """
                INSERT INTO tickets (issue, limit_nanos) VALUES (?, ?)
                ON CONFLICT(issue) DO UPDATE SET limit_nanos = excluded.limit_nanos
                """,
                (issue, nanos),
            )
            status = self._status(db, issue)
            if status["available_nanos"] < 0:
                raise BudgetError("The budget cannot be lower than spent and reserved costs.")
            return status

    def reserve(self, issue: str, operation: str, cents: int) -> BudgetStatus:
        return self.reserve_nanos(issue, operation, cents * NANOS_PER_CENT)

    def reserve_nanos(self, issue: str, operation: str, nanos: int) -> BudgetStatus:
        issue = self._issue_key(issue)
        if not operation.strip() or not 0 < nanos <= MAX_NANOS:
            raise BudgetError("Provide an operation ID and a positive reservation.")
        with self._transaction() as db:
            status = self._status(db, issue)
            existing = db.execute(
                "SELECT reserved_nanos, actual_nanos FROM reservations WHERE issue = ? AND operation = ?",
                (issue, operation),
            ).fetchone()
            if existing is not None:
                reserved, actual = existing
                if reserved != nanos:
                    raise BudgetError("This operation ID already has a different reservation.")
                return {**status, "reservation": "settled" if actual is not None else "existing"}
            if status["available_nanos"] < nanos:
                raise BudgetError("This ticket has insufficient available funds for this reservation.")
            try:
                db.execute(
                    "INSERT INTO reservations (issue, operation, reserved_nanos) VALUES (?, ?, ?)",
                    (issue, operation, nanos),
                )
            except sqlite3.IntegrityError:
                raise BudgetError("This chat operation is already associated with another ticket.") from None
            return {**self._status(db, issue), "reservation": "created"}

    def settle(self, issue: str, operation: str, cents: int) -> BudgetStatus:
        return self.settle_nanos(issue, operation, cents * NANOS_PER_CENT)

    def settle_nanos(self, issue: str, operation: str, nanos: int) -> BudgetStatus:
        issue = self._issue_key(issue)
        if not 0 <= nanos <= MAX_NANOS:
            raise BudgetError("Actual cost must be zero or more.")
        with self._transaction() as db:
            row = db.execute(
                "SELECT actual_nanos FROM reservations WHERE issue = ? AND operation = ?",
                (issue, operation),
            ).fetchone()
            if row is None:
                raise BudgetError(f"No reservation for {issue} operation {operation}.")
            if row[0] is not None and row[0] != nanos:
                raise BudgetError("This operation has already settled at a different cost.")
            db.execute(
                "UPDATE reservations SET actual_nanos = ? WHERE issue = ? AND operation = ?",
                (nanos, issue, operation),
            )
            return self._status(db, issue)
