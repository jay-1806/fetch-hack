import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from tempfile import TemporaryDirectory
from unittest import TestCase

from fetch_hack.budget import BudgetError, BudgetLedger


class LedgerTests(TestCase):
    def test_repeated_calls_keep_fractional_cents(self) -> None:
        with TemporaryDirectory() as directory:
            ledger = BudgetLedger(Path(directory) / "budget.sqlite3")
            ledger.set_limit("OPS-42", 1)
            for operation in ("first", "second"):
                ledger.reserve_nanos("OPS-42", operation, 100_000)
                ledger.settle_nanos("OPS-42", operation, 44_460)
            result = ledger.status("OPS-42")
            self.assertEqual(result["spent_nanos"], 88_920)
            self.assertEqual(result["available_nanos"], 9_911_080)

    def test_competing_reservations_cannot_share_the_same_available_funds(self) -> None:
        with TemporaryDirectory() as directory:
            ledger = BudgetLedger(Path(directory) / "budget.sqlite3")
            ledger.set_limit("OPS-42", 1)
            start = Barrier(2)

            def reserve(operation: str) -> str:
                start.wait(timeout=5)
                try:
                    return ledger.reserve_nanos("OPS-42", operation, 6_000_000)["reservation"]
                except BudgetError:
                    return "refused"

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(reserve, ("first", "second")))
            self.assertCountEqual(outcomes, ["created", "refused"])
            self.assertEqual(ledger.status("OPS-42")["available_nanos"], 4_000_000)

    def test_existing_cent_database_keeps_spend_and_pending_reservations(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "budget.sqlite3"
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE tickets (
                        issue TEXT PRIMARY KEY,
                        limit_cents INTEGER NOT NULL CHECK (limit_cents > 0)
                    );
                    CREATE TABLE reservations (
                        issue TEXT NOT NULL REFERENCES tickets(issue),
                        operation TEXT NOT NULL,
                        reserved_cents INTEGER NOT NULL CHECK (reserved_cents > 0),
                        actual_cents INTEGER CHECK (actual_cents >= 0),
                        PRIMARY KEY (issue, operation)
                    );
                    INSERT INTO tickets VALUES ('OPS-42', 5);
                    INSERT INTO reservations VALUES ('OPS-42', 'paid', 2, 1);
                    INSERT INTO reservations VALUES ('OPS-42', 'pending', 2, NULL);
                """)
            ledger = BudgetLedger(path)
            status = ledger.status("OPS-42")
            self.assertEqual(status["spent_nanos"], 10_000_000)
            self.assertEqual(status["reserved_nanos"], 20_000_000)
            self.assertEqual(ledger.settle("OPS-42", "pending", 0)["available_cents"], 4)
