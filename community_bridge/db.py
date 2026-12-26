"""SQLite schema, connections, transactions and synthetic seed data (SPEC section 4)."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .errors import AppError, StartupError

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "community_bridge.db"
LOCK_TIMEOUT_SECONDS = 5.0

# Foreign keys include nonprofit_id, so the database itself refuses a record
# that mixes two nonprofits. STRICT stops a float being stored as cents.
TABLES = {
    "nonprofits": """
        CREATE TABLE nonprofits (
            id   TEXT PRIMARY KEY,
            name TEXT NOT NULL
        ) STRICT""",
    "staff": """
        CREATE TABLE staff (
            id           TEXT PRIMARY KEY,
            nonprofit_id TEXT NOT NULL REFERENCES nonprofits (id),
            name         TEXT NOT NULL,
            role         TEXT NOT NULL CHECK (role IN ('case_worker', 'program_manager', 'finance')),
            UNIQUE (nonprofit_id, id)
        ) STRICT""",
    "participants": """
        CREATE TABLE participants (
            id           TEXT PRIMARY KEY,
            nonprofit_id TEXT NOT NULL REFERENCES nonprofits (id),
            name         TEXT NOT NULL,
            UNIQUE (nonprofit_id, id)
        ) STRICT""",
    "funds": """
        CREATE TABLE funds (
            id              TEXT PRIMARY KEY,
            nonprofit_id    TEXT NOT NULL REFERENCES nonprofits (id),
            name            TEXT NOT NULL,
            allocated_cents INTEGER NOT NULL CHECK (allocated_cents >= 0),
            UNIQUE (nonprofit_id, id)
        ) STRICT""",
    "requests": """
        CREATE TABLE requests (
            seq             INTEGER PRIMARY KEY AUTOINCREMENT,
            id              TEXT NOT NULL UNIQUE,
            nonprofit_id    TEXT NOT NULL,
            participant_id  TEXT NOT NULL,
            fund_id         TEXT NOT NULL,
            purpose         TEXT NOT NULL,
            amount_cents    INTEGER NOT NULL CHECK (amount_cents > 0),
            status          TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'paid')),
            idempotency_key TEXT NOT NULL,
            created_by      TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            decided_by      TEXT,
            decided_at      TEXT,
            decision_reason TEXT,
            UNIQUE (nonprofit_id, id),
            UNIQUE (created_by, idempotency_key),
            CHECK ((status = 'pending') = (decided_by IS NULL)),
            FOREIGN KEY (nonprofit_id, participant_id) REFERENCES participants (nonprofit_id, id),
            FOREIGN KEY (nonprofit_id, fund_id)        REFERENCES funds (nonprofit_id, id),
            FOREIGN KEY (nonprofit_id, created_by)     REFERENCES staff (nonprofit_id, id),
            FOREIGN KEY (nonprofit_id, decided_by)     REFERENCES staff (nonprofit_id, id)
        ) STRICT""",
    "payments": """
        CREATE TABLE payments (
            request_id   TEXT PRIMARY KEY,
            nonprofit_id TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            recorded_by  TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            FOREIGN KEY (nonprofit_id, request_id)  REFERENCES requests (nonprofit_id, id),
            FOREIGN KEY (nonprofit_id, recorded_by) REFERENCES staff (nonprofit_id, id)
        ) STRICT""",
}

SEED = {
    "nonprofits": [
        ("np-bridge", "Community Bridge"),
        ("np-harbor", "Harbor Relief"),
    ],
    "staff": [
        ("bridge-case", "np-bridge", "Casey Bridge", "case_worker"),
        ("bridge-manager", "np-bridge", "Morgan Bridge", "program_manager"),
        ("bridge-finance", "np-bridge", "Finley Bridge", "finance"),
        ("harbor-case", "np-harbor", "Casey Harbor", "case_worker"),
        ("harbor-manager", "np-harbor", "Morgan Harbor", "program_manager"),
        ("harbor-finance", "np-harbor", "Finley Harbor", "finance"),
    ],
    "participants": [
        ("bridge-p1", "np-bridge", "Ana Example"),
        ("bridge-p2", "np-bridge", "Marcus Sample"),
        ("harbor-p1", "np-harbor", "Priya Example"),
        ("harbor-p2", "np-harbor", "Tom Sample"),
    ],
    "funds": [
        ("bridge-rent", "np-bridge", "Rent Relief Fund", 10_000_00),
        ("bridge-transit", "np-bridge", "Transportation Fund", 500_00),
        ("harbor-housing", "np-harbor", "Housing Fund", 8_000_00),
        ("harbor-utility", "np-harbor", "Utility Fund", 1_500_00),
    ],
}


def configured_path() -> Path:
    return Path(os.environ.get("CB_DB_PATH") or DEFAULT_DB_PATH).resolve()


def connect(path: Path, timeout: float = LOCK_TIMEOUT_SECONDS) -> sqlite3.Connection:
    """Open an existing database. mode=rw means a missing file is never created here."""
    # isolation_level=None: transactions are started only by transaction() below.
    conn = sqlite3.connect(
        f"{Path(path).resolve().as_uri()}?mode=rw", uri=True, timeout=timeout, isolation_level=None
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, write: bool):
    """Commit on success, roll back on any error.

    Writes use BEGIN IMMEDIATE, which takes SQLite's single write lock *before*
    anything is read. A competing approval therefore waits here and then reads
    the balance left by the first one (R-08).
    """
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield
        conn.execute("COMMIT")
    except BaseException as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        if isinstance(exc, sqlite3.OperationalError) and exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY:
            raise AppError("BUSY", "The database is busy. Nothing was changed; try again.") from exc
        raise


def reset(path: Path) -> None:
    """Recreate every table with seed data only, in one transaction (R-15)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    try:
        conn = connect(path)
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            with transaction(conn, write=True):
                for table in reversed(TABLES):
                    conn.execute(f"DROP TABLE IF EXISTS {table}")
                for ddl in TABLES.values():
                    conn.execute(ddl)
                for table, rows in SEED.items():
                    marks = ", ".join("?" * len(rows[0]))
                    conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
        finally:
            conn.close()
    except (sqlite3.DatabaseError, AppError) as exc:
        raise StartupError(f"Could not reset {path}: {exc}") from exc
