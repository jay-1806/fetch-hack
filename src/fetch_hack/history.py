from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

from .metered import format_nanos_usd

_VALID_STATES = frozenset({"running", "paused", "succeeded", "failed"})
_SEARCHABLE_STATES = ("succeeded", "failed", "paused")
_MIN_COMPARABLE_RUNS = 5
_TASK_SIM_THRESHOLD = 0.35
_COMBINED_SIM_THRESHOLD = 0.30

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "for", "from", "had", "has", "have", "he", "her", "hers", "him", "his",
    "if", "in", "into", "is", "it", "its", "of", "on", "or", "our", "she",
    "should", "so", "than", "that", "the", "their", "them", "then", "there",
    "these", "they", "this", "those", "to", "too", "under", "up", "was",
    "we", "were", "what", "when", "where", "which", "while", "who", "will",
    "with", "would", "you", "your",
})

_SYNONYMS: dict[str, str] = {
    # CI / build / test
    "ci": "ci",
    "continuous": "ci",
    "pipeline": "ci",
    "pipelines": "ci",
    "workflow": "ci",
    "workflows": "ci",
    "actions": "ci",
    "runner": "ci",
    "runners": "ci",
    "build": "build",
    "builds": "build",
    "building": "build",
    "test": "test",
    "tests": "test",
    "testing": "test",
    "pytest": "test",
    "lint": "lint",
    "linter": "lint",
    "flaky": "flaky",
    "flake": "flaky",
    "intermittent": "flaky",
    "unstable": "flaky",
    # Webhook / delivery / retry
    "webhook": "webhook",
    "webhooks": "webhook",
    "hook": "webhook",
    "hooks": "webhook",
    "callback": "webhook",
    "callbacks": "webhook",
    "delivery": "delivery",
    "deliveries": "delivery",
    "deliver": "delivery",
    "delivered": "delivery",
    "delivering": "delivery",
    "dispatch": "delivery",
    "dispatched": "delivery",
    "dispatching": "delivery",
    "retry": "retry",
    "retries": "retry",
    "retried": "retry",
    "retrying": "retry",
    "backoff": "retry",
    "reattempt": "retry",
    "reattempts": "retry",
    # Database / slow query
    "database": "database",
    "databases": "database",
    "db": "database",
    "postgres": "database",
    "postgresql": "database",
    "mysql": "database",
    "sqlite": "database",
    "sql": "database",
    "rds": "database",
    "slow": "slow",
    "latency": "slow",
    "sluggish": "slow",
    "bottleneck": "slow",
    "lag": "slow",
    "query": "query",
    "queries": "query",
    "select": "query",
    "scan": "query",
    "lookup": "query",
    "index": "index",
    "indexes": "index",
    "indexing": "index",
    "indexed": "index",
    "migration": "migration",
    "migrations": "migration",
    "migrate": "migration",
    # Generic technical tokens
    "error": "error",
    "errors": "error",
    "fail": "error",
    "failed": "error",
    "failing": "error",
    "failure": "error",
    "failures": "error",
    "crash": "error",
    "crashed": "error",
    "timeout": "timeout",
    "timeouts": "timeout",
    "timed": "timeout",
    "fix": "fix",
    "fixed": "fix",
    "fixing": "fix",
    "resolve": "fix",
    "resolved": "fix",
    "repair": "fix",
    "patch": "fix",
    "debug": "debug",
    "debugging": "debug",
    "investigate": "debug",
    "diagnose": "debug",
    "triage": "debug",
    "optimize": "optimize",
    "optimizing": "optimize",
    "optimization": "optimize",
    "tune": "optimize",
    "tuning": "optimize",
    "performance": "optimize",
    "perf": "optimize",
    "job": "job",
    "jobs": "job",
    "worker": "job",
    "workers": "job",
    "queue": "queue",
    "queued": "queue",
    "cache": "cache",
    "caching": "cache",
    "cached": "cache",
    "auth": "auth",
    "authentication": "auth",
    "token": "auth",
    "tokens": "auth",
}

_LOW_WEIGHT_TOKENS = frozenset({"fix", "debug", "optimize", "error"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS work_runs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    owner TEXT NOT NULL,
    ticket TEXT NOT NULL,
    task TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('running', 'paused', 'succeeded', 'failed')),
    data TEXT NOT NULL,
    claim_token TEXT
);

CREATE INDEX IF NOT EXISTS idx_work_runs_owner_ticket_seq
    ON work_runs (owner, ticket, seq DESC);

CREATE INDEX IF NOT EXISTS idx_work_runs_owner_state
    ON work_runs (owner, state);

CREATE TABLE IF NOT EXISTS work_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES work_runs (id)
);

CREATE INDEX IF NOT EXISTS idx_work_events_run_seq
    ON work_events (run_id, seq ASC);

CREATE TABLE IF NOT EXISTS work_messages (
    owner TEXT NOT NULL,
    message TEXT NOT NULL,
    run_id TEXT NOT NULL,
    PRIMARY KEY (owner, message),
    FOREIGN KEY (run_id) REFERENCES work_runs (id)
);

CREATE TABLE IF NOT EXISTS work_vectors (
    run_id TEXT PRIMARY KEY,
    vector TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES work_runs (id)
);
"""


@dataclass
class Run:
    id: str
    owner: str
    ticket: str
    task: str
    state: str
    data: dict[str, Any]


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in re.findall(r"[a-z0-9]+", text.lower()):
        if raw in _STOPWORDS:
            continue
        canonical = _SYNONYMS.get(raw, raw)
        if canonical not in _STOPWORDS:
            tokens.append(canonical)
    return tokens


def _vectorize(text: str) -> dict[str, float]:
    counts = Counter(_tokenize(text))
    if not counts:
        return {}
    vec: dict[str, float] = {}
    for token, count in counts.items():
        weight = 0.5 if token in _LOW_WEIGHT_TOKENS else 1.0
        vec[token] = float(count) * weight
    norm = math.sqrt(sum(v * v for v in vec.values()))
    if norm == 0.0:
        return {}
    return {k: v / norm for k, v in vec.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(val * b[tok] for tok, val in a.items() if tok in b)
    if dot == 0.0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _is_valid_nanos(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _row_to_run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        owner=row["owner"],
        ticket=row["ticket"],
        task=row["task"],
        state=row["state"],
        data=json.loads(row["data"]),
    )


class History:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._claims: dict[str, str] = {}
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, isolation_level=None, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def begin(
        self,
        owner: str,
        ticket: str,
        task: str,
        message: str,
        data: dict[str, Any],
    ) -> tuple[Run, bool]:
        payload = json.dumps(data)
        run_id = uuid.uuid4().hex
        claim_token = uuid.uuid4().hex
        initial_vec = json.dumps(_vectorize(task))

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                msg_row = conn.execute(
                    "SELECT run_id FROM work_messages WHERE owner = ? AND message = ?",
                    (owner, message),
                ).fetchone()
                if msg_row is not None:
                    existing_row = conn.execute(
                        "SELECT id, owner, ticket, task, state, data FROM work_runs WHERE id = ? AND owner = ?",
                        (msg_row["run_id"], owner),
                    ).fetchone()
                    conn.execute("COMMIT")
                    return _row_to_run(existing_row), False

                active_row = conn.execute(
                    """
                    SELECT id, owner, ticket, task, state, data
                    FROM work_runs
                    WHERE owner = ? AND ticket = ? AND state IN ('running', 'paused')
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (owner, ticket),
                ).fetchone()
                if active_row is not None:
                    conn.execute(
                        "INSERT INTO work_messages (owner, message, run_id) VALUES (?, ?, ?)",
                        (owner, message, active_row["id"]),
                    )
                    conn.execute("COMMIT")
                    return _row_to_run(active_row), False

                conn.execute(
                    """
                    INSERT INTO work_runs (id, owner, ticket, task, state, data, claim_token)
                    VALUES (?, ?, ?, ?, 'running', ?, ?)
                    """,
                    (run_id, owner, ticket, task, payload, claim_token),
                )
                conn.execute(
                    "INSERT INTO work_messages (owner, message, run_id) VALUES (?, ?, ?)",
                    (owner, message, run_id),
                )
                conn.execute(
                    "INSERT INTO work_vectors (run_id, vector) VALUES (?, ?)",
                    (run_id, initial_vec),
                )
                conn.execute(
                    "INSERT INTO work_events (run_id, kind, detail, timestamp) VALUES (?, 'claimed', '{}', ?)",
                    (run_id, datetime.now(timezone.utc).isoformat()),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        self._claims[run_id] = claim_token
        return Run(
            id=run_id,
            owner=owner,
            ticket=ticket,
            task=task,
            state="running",
            data=json.loads(payload),
        ), True

    def resume(self, owner: str, ticket: str, message: str, expected_id: str) -> tuple[Run | None, bool]:
        claim_token = uuid.uuid4().hex

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                latest_row = conn.execute(
                    """
                    SELECT id, owner, ticket, task, state, data
                    FROM work_runs
                    WHERE owner = ? AND ticket = ?
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (owner, ticket),
                ).fetchone()

                msg_row = conn.execute(
                    "SELECT run_id FROM work_messages WHERE owner = ? AND message = ?",
                    (owner, message),
                ).fetchone()
                if msg_row is not None:
                    conn.execute("COMMIT")
                    return (_row_to_run(latest_row) if latest_row is not None else None), False

                if latest_row is None:
                    conn.execute("COMMIT")
                    return None, False

                if latest_row["id"] != expected_id or latest_row["state"] != "paused":
                    conn.execute("COMMIT")
                    return _row_to_run(latest_row), False

                run_id = latest_row["id"]
                cur = conn.execute(
                    """
                    UPDATE work_runs
                    SET state = 'running', claim_token = ?
                    WHERE id = ? AND owner = ? AND state = 'paused'
                    """,
                    (claim_token, run_id, owner),
                )
                if cur.rowcount != 1:
                    conn.execute("ROLLBACK")
                    return _row_to_run(latest_row), False

                conn.execute(
                    "INSERT INTO work_messages (owner, message, run_id) VALUES (?, ?, ?)",
                    (owner, message, run_id),
                )
                conn.execute(
                    "INSERT INTO work_events (run_id, kind, detail, timestamp) VALUES (?, 'claimed', '{}', ?)",
                    (run_id, datetime.now(timezone.utc).isoformat()),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        self._claims[run_id] = claim_token
        resumed = _row_to_run(latest_row)
        resumed.state = "running"
        return resumed, True

    def recover_stale(self, owner: str, ticket: str) -> None:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                run = conn.execute(
                    """
                    SELECT id, data
                    FROM work_runs
                    WHERE owner = ? AND ticket = ? AND state = 'running'
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (owner, ticket),
                ).fetchone()
                if run is None:
                    conn.execute("COMMIT")
                    return

                run_id = run["id"]
                latest = conn.execute(
                    """
                    SELECT timestamp
                    FROM work_events
                    WHERE run_id = ?
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (run_id,),
                ).fetchone()
                if latest is None:
                    conn.execute("COMMIT")
                    return

                now = datetime.now(timezone.utc)
                latest_ts = datetime.fromisoformat(latest["timestamp"])
                if latest_ts.tzinfo is None:
                    latest_ts = latest_ts.replace(tzinfo=timezone.utc)
                if (now - latest_ts).total_seconds() < 180:
                    conn.execute("COMMIT")
                    return

                events = conn.execute(
                    """
                    SELECT kind, detail
                    FROM work_events
                    WHERE run_id = ? AND kind IN ('intent', 'action', 'action_refused')
                    ORDER BY seq ASC
                    """,
                    (run_id,),
                ).fetchall()

                unmatched_intents: set[str] = set()
                has_unmatched_without_id = False
                has_null_actual_nanos = False

                for event in events:
                    detail = json.loads(event["detail"]) if event["detail"] else {}
                    if not isinstance(detail, dict):
                        detail = {}
                    kind = event["kind"]
                    op_id = detail.get("operation_id")

                    if kind == "intent":
                        if op_id is None:
                            has_unmatched_without_id = True
                        else:
                            unmatched_intents.add(str(op_id))
                    elif kind in ("action", "action_refused"):
                        if op_id is not None:
                            unmatched_intents.discard(str(op_id))
                        if kind == "action" and "actual_nanos" in detail and detail["actual_nanos"] is None:
                            has_null_actual_nanos = True

                charge_pending = has_unmatched_without_id or bool(unmatched_intents) or has_null_actual_nanos

                data = json.loads(run["data"]) if run["data"] else {}
                if not isinstance(data, dict):
                    data = {}
                if charge_pending:
                    data["charge_pending"] = True
                data["note"] = (
                    "Interrupted run has a charge to verify. Cancel to start another run; the ledger still includes its hold."
                    if charge_pending else
                    "Interrupted run is paused. Approve its current limit or submit a feasible plan to resume."
                )

                conn.execute(
                    """
                    UPDATE work_runs
                    SET state = 'paused',
                        claim_token = NULL,
                        data = ?
                    WHERE id = ? AND state = 'running'
                    """,
                    (json.dumps(data), run_id),
                )
                conn.execute(
                    """
                    INSERT INTO work_events (run_id, kind, detail, timestamp)
                    VALUES (?, 'paused', ?, ?)
                    """,
                    (
                        run_id,
                        json.dumps({"reason": "stale_claim_recovered", "charge_pending": charge_pending}),
                        now.isoformat(),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _fetch_run(self, query: str, params: tuple[Any, ...]) -> Run | None:
        with closing(self._connect()) as conn:
            row = conn.execute(query, params).fetchone()
        return _row_to_run(row) if row is not None else None

    def latest(self, owner: str, ticket: str) -> Run | None:
        """Return the most recent Work Run for an owner and ticket."""
        return self._fetch_run(
            """
            SELECT id, owner, ticket, task, state, data
            FROM work_runs
            WHERE owner = ? AND ticket = ?
            ORDER BY seq DESC
            LIMIT 1
            """,
            (owner, ticket),
        )

    def by_message(self, owner: str, message: str) -> Run | None:
        """Return the Work Run already recorded for an owner and message ID."""
        return self._fetch_run(
            """
            SELECT r.id, r.owner, r.ticket, r.task, r.state, r.data
            FROM work_messages AS m
            JOIN work_runs AS r ON r.id = m.run_id AND r.owner = m.owner
            WHERE m.owner = ? AND m.message = ?
            """,
            (owner, message),
        )

    def latest_succeeded(self, owner: str, ticket: str) -> Run | None:
        """Return the most recent succeeded Work Run for an owner and ticket."""
        return self._fetch_run(
            """
            SELECT id, owner, ticket, task, state, data
            FROM work_runs
            WHERE owner = ? AND ticket = ? AND state = 'succeeded'
            ORDER BY seq DESC
            LIMIT 1
            """,
            (owner, ticket),
        )

    def succeeded_tickets(self, owner: str) -> set[str]:
        """Return the set of ticket IDs already completed by this owner."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT ticket
                FROM work_runs
                WHERE owner = ? AND state = 'succeeded'
                """,
                (owner,),
            ).fetchall()
        return {str(row["ticket"]) for row in rows}

    def save(self, run: Run, kind: str, detail: dict[str, Any]) -> None:
        if run.state not in _VALID_STATES:
            raise ValueError(f"Invalid run state: {run.state!r}")

        claim_token = self._claims.get(run.id)
        if claim_token is None:
            raise RuntimeError(f"No active claim held for run {run.id!r}")

        payload = json.dumps(run.data)
        detail_json = json.dumps(detail)
        timestamp = datetime.now(timezone.utc).isoformat()
        next_claim_token = claim_token if run.state == "running" else None

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT owner, ticket, task, state, claim_token FROM work_runs WHERE id = ?",
                    (run.id,),
                ).fetchone()
                if row is None:
                    raise RuntimeError(f"Run {run.id!r} does not exist")
                if row["owner"] != run.owner or row["ticket"] != run.ticket:
                    raise RuntimeError(f"Owner/ticket mismatch for run {run.id!r}")
                if row["state"] != "running" or row["claim_token"] != claim_token:
                    raise RuntimeError(f"Claim is no longer active for run {run.id!r}")

                conn.execute(
                    """
                    UPDATE work_runs
                    SET state = ?, data = ?, claim_token = ?
                    WHERE id = ? AND owner = ?
                    """,
                    (run.state, payload, next_claim_token, run.id, run.owner),
                )
                conn.execute(
                    """
                    INSERT INTO work_events (run_id, kind, detail, timestamp)
                    VALUES (?, ?, ?, ?)
                    """,
                    (run.id, kind, detail_json, timestamp),
                )

                if kind == "lesson":
                    lesson_rows = conn.execute(
                        """
                        SELECT detail
                        FROM work_events
                        WHERE run_id = ? AND kind = 'lesson'
                        ORDER BY seq ASC
                        """,
                        (run.id,),
                    ).fetchall()
                    parts = [row["task"]]
                    for lrow in lesson_rows:
                        ldetail = json.loads(lrow["detail"])
                        ltext = ldetail.get("text")
                        if isinstance(ltext, str) and ltext:
                            parts.append(ltext)
                    vec_json = json.dumps(_vectorize(" ".join(parts)))
                    conn.execute(
                        "INSERT OR REPLACE INTO work_vectors (run_id, vector) VALUES (?, ?)",
                        (run.id, vec_json),
                    )

                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        if run.state != "running":
            self._claims.pop(run.id, None)

    def events(self, run: Run) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT e.kind, e.detail, e.timestamp
                FROM work_events AS e
                JOIN work_runs AS r ON r.id = e.run_id
                WHERE e.run_id = ? AND r.owner = ?
                ORDER BY e.seq ASC
                """,
                (run.id, run.owner),
            ).fetchall()
        return [
            {
                "kind": row["kind"],
                "detail": json.loads(row["detail"]),
                "timestamp": row["timestamp"],
            }
            for row in rows
        ]

    def recommendation(self, owner: str, task: str) -> str | None:
        query_vec = _vectorize(task)
        if not query_vec:
            return None

        with closing(self._connect()) as conn:
            conn.execute("BEGIN")
            run_rows = conn.execute(
                """
                SELECT r.id, r.task, r.state, v.vector
                FROM work_runs AS r
                LEFT JOIN work_vectors AS v ON v.run_id = r.id
                WHERE r.owner = ? AND r.state IN (?, ?, ?)
                ORDER BY r.seq ASC
                """,
                (owner, *_SEARCHABLE_STATES),
            ).fetchall()

            comparable: list[tuple[float, str, str, int]] = []
            for rrow in run_rows:
                task_sim = _cosine(query_vec, _vectorize(rrow["task"]))
                if task_sim < _TASK_SIM_THRESHOLD:
                    continue

                if rrow["vector"] is not None:
                    stored_vec = json.loads(rrow["vector"])
                else:
                    stored_vec = _vectorize(rrow["task"])

                combined_sim = _cosine(query_vec, stored_vec)
                if combined_sim < _COMBINED_SIM_THRESHOLD:
                    continue

                action_rows = conn.execute(
                    """
                    SELECT detail
                    FROM work_events
                    WHERE run_id = ? AND kind = 'action'
                    ORDER BY seq ASC
                    """,
                    (rrow["id"],),
                ).fetchall()

                total_nanos = self._measured_run_cost(action_rows)
                if total_nanos is None:
                    continue

                comparable.append((combined_sim, rrow["id"], rrow["state"], total_nanos))

        if len(comparable) < _MIN_COMPARABLE_RUNS:
            return None

        comparable.sort(key=lambda item: (-item[0], item[1]))
        succeeded = [item for item in comparable if item[2] == "succeeded"]
        diagnostic = [item for item in comparable if item[2] in ("failed", "paused")]

        # Bound the chat response while retaining all qualifying runs in the median.
        citations = [
            f"{run_id} ({state}: {format_nanos_usd(nanos)})"
            for _, run_id, state, nanos in comparable[:8]
        ]

        if succeeded:
            costs = sorted(item[3] for item in succeeded)
            mid = len(costs) // 2
            if len(costs) % 2 == 1:
                median_nanos = costs[mid]
            else:
                median_nanos = (costs[mid - 1] + costs[mid]) // 2

            diag_note = ""
            if diagnostic:
                diag_ids = ", ".join(
                    f"{run_id} ({state}: {format_nanos_usd(nanos)})"
                    for _, run_id, state, nanos in diagnostic[:3]
                )
                diag_note = f" Diagnostic evidence only (excluded from median): {diag_ids}."

            return (
                f"Recommended budget: {format_nanos_usd(median_nanos)} "
                f"(median of {len(succeeded)} succeeded out of {len(comparable)} comparable measured runs). "
                f"Comparable runs: {', '.join(citations)}.{diag_note}"
            )

        return (
            f"Insufficient successful comparable runs for a completion budget recommendation "
            f"(0 succeeded out of {len(comparable)} comparable measured runs; failed/paused costs are diagnostic evidence only). "
            f"Measured records: {', '.join(citations)}."
        )

    @staticmethod
    def _measured_run_cost(action_rows: list[sqlite3.Row]) -> int | None:
        if not action_rows:
            return None

        by_op_id: dict[str, Any] = {}
        unkeyed_nanos: list[Any] = []

        for arow in action_rows:
            detail = json.loads(arow["detail"])
            if not isinstance(detail, dict):
                return None
            op_id = detail.get("operation_id")
            actual_nanos = detail.get("actual_nanos")
            if isinstance(op_id, str) and op_id:
                by_op_id[op_id] = actual_nanos
            else:
                unkeyed_nanos.append(actual_nanos)

        all_nanos = [*by_op_id.values(), *unkeyed_nanos]
        if not all_nanos:
            return None
        if not all(_is_valid_nanos(val) for val in all_nanos):
            return None
        return sum(all_nanos)
