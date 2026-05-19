"""SQLite-backed mint history. Single-file, no external DB dependency."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import List, Optional, Tuple

from config import DB_PATH


SCHEMA = """
CREATE TABLE IF NOT EXISTS mint_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    chain_key       TEXT    NOT NULL,
    contract        TEXT    NOT NULL,
    tx_hash         TEXT,
    status          TEXT    NOT NULL,           -- pending | success | failed
    error           TEXT,
    quantity        INTEGER NOT NULL DEFAULT 1,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mint_user_time
    ON mint_history (user_id, created_at DESC);
"""


@contextmanager
def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db() -> None:
    with _conn() as con:
        con.executescript(SCHEMA)


def record_mint(
    user_id: int,
    chain_key: str,
    contract: str,
    status: str,
    tx_hash: Optional[str] = None,
    error: Optional[str] = None,
    quantity: int = 1,
) -> int:
    with _conn() as con:
        cur = con.execute(
            """
            INSERT INTO mint_history
              (user_id, chain_key, contract, tx_hash, status, error, quantity, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, chain_key, contract, tx_hash, status, error, quantity, int(time.time())),
        )
        return cur.lastrowid


def recent_mints(user_id: int, limit: int = 5) -> List[sqlite3.Row]:
    with _conn() as con:
        cur = con.execute(
            """
            SELECT * FROM mint_history
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, limit),
        )
        return cur.fetchall()


def mints_in_window(user_id: int, window_seconds: int) -> int:
    """Count mints by user within the last `window_seconds`. Used for rate limiting."""
    cutoff = int(time.time()) - window_seconds
    with _conn() as con:
        cur = con.execute(
            """
            SELECT COUNT(*) AS n FROM mint_history
            WHERE user_id = ? AND created_at >= ?
            """,
            (user_id, cutoff),
        )
        return int(cur.fetchone()["n"])
