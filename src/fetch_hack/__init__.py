import argparse
import json
import sqlite3
from pathlib import Path

from .budget import BudgetError, BudgetLedger


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage spending per Jira issue in USD cents.")
    parser.add_argument("--db", type=Path, default=Path("ticket-budgets.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show a ticket's spend and remaining budget").add_argument("issue")
    set_limit = commands.add_parser("set", help="set a ticket's spending limit")
    set_limit.add_argument("issue")
    set_limit.add_argument("cents", type=int)
    reserve = commands.add_parser("reserve", help="reserve funds before paid work")
    reserve.add_argument("issue")
    reserve.add_argument("operation")
    reserve.add_argument("cents", type=int)
    settle = commands.add_parser("settle", help="record the actual cost, or zero to release a reservation")
    settle.add_argument("issue")
    settle.add_argument("operation")
    settle.add_argument("cents", type=int)
    args = parser.parse_args()

    ledger = BudgetLedger(args.db)
    try:
        match args.command:
            case "status":
                result = ledger.status(args.issue)
            case "set":
                result = ledger.set_limit(args.issue, args.cents)
            case "reserve":
                result = ledger.reserve(args.issue, args.operation, args.cents)
            case "settle":
                result = ledger.settle(args.issue, args.operation, args.cents)
    except (BudgetError, sqlite3.Error, OverflowError) as exc:
        parser.exit(1, f"fetch-hack: {exc}\n")
    print(json.dumps(result))
