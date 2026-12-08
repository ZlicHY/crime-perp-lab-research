"""A two-connection SQLite experiment. The adapter is only an in-memory trace."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


LIMIT_CENTS = 100
SYNTHETIC_LOSS_CENTS = -120
SIGNAL_ID = "synthetic-signal"
ORIGINAL_ID = "synthetic-order-01"
SCENARIOS = ("loss_before_grant", "loss_after_grant", "loss_during_fake_call")


def _open(path):
    conn = sqlite3.connect(path, timeout=0)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _claim(conn, client_id):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "INSERT INTO intent VALUES (?, ?, 'RESERVED') ON CONFLICT(signal_id) DO NOTHING",
            (SIGNAL_ID, client_id),
        )
        original, = conn.execute("SELECT client_id FROM intent WHERE signal_id=?", (SIGNAL_ID,)).fetchone()
        return original, cursor.rowcount == 1


def _grant(conn):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        pnl, = conn.execute("SELECT COALESCE(SUM(pnl_cents), 0) FROM close_ledger").fetchone()
        status = "GRANTED" if pnl > -LIMIT_CENTS else "HELD"
        cursor = conn.execute(
            "UPDATE intent SET status=? WHERE signal_id=? AND status='RESERVED'", (status, SIGNAL_ID),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("intent is no longer reserved")
        return status, pnl


def _book_loss(conn):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO close_ledger VALUES ('synthetic-close', ?)", (SYNTHETIC_LOSS_CENTS,))


def run_case(path, scenario):
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario: {scenario}")
    with closing(_open(path)) as opener, closing(_open(path)) as peer:
        opener.executescript(
            "CREATE TABLE intent (signal_id TEXT PRIMARY KEY, client_id TEXT UNIQUE, status TEXT);"
            "CREATE TABLE close_ledger (close_id TEXT PRIMARY KEY, pnl_cents INTEGER NOT NULL);"
        )
        original_id, claimed = _claim(opener, ORIGINAL_ID)
        if not claimed:
            raise RuntimeError("expected a new synthetic database")

        if scenario == "loss_before_grant":
            _book_loss(peer)
        decision, pnl_at_grant = _grant(opener)
        if scenario == "loss_after_grant":
            _book_loss(peer)

        fake_calls = []

        def fake_adapter():
            if opener.in_transaction:
                raise RuntimeError("cannot call the fake adapter inside a SQLite transaction")
            fake_calls.append(original_id)
            if scenario == "loss_during_fake_call":
                _book_loss(peer)

        if decision == "GRANTED":
            fake_adapter()

        retry_id, retry_claimed = _claim(peer, "replacement-id")
        pnl_after, = peer.execute("SELECT COALESCE(SUM(pnl_cents), 0) FROM close_ledger").fetchone()
        return {
            "scenario": scenario,
            "decision": decision,
            "pnl_at_grant_cents": pnl_at_grant,
            "final_pnl_cents": pnl_after,
            "fake_adapter_ids": fake_calls,
            "retry_kept_original_id": retry_id == original_id and not retry_claimed,
        }


def main():
    with TemporaryDirectory(prefix="dispatch-boundary-") as root:
        cases = [run_case(Path(root) / f"{scenario}.sqlite", scenario) for scenario in SCENARIOS]
        print(json.dumps(cases, indent=2))


if __name__ == "__main__":
    main()
