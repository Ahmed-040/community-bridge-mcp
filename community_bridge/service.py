"""Business rules and permissions. Knows nothing about MCP (SPEC sections 3 and 6)."""

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ValidationError

from . import db, models as m
from .errors import AppError, StartupError
from .money import format_usd, parse_usd


@dataclass(frozen=True)
class Caller:
    staff_id: str
    nonprofit_id: str
    role: str


@dataclass(frozen=True)
class Operation:
    description: str
    input: type[BaseModel]
    output: type[BaseModel]
    run: Callable[[sqlite3.Connection, Caller, BaseModel], BaseModel]
    role: str | None = None  # the only role allowed to write; None means read-only, open to all roles

    @property
    def writes(self) -> bool:
        return self.role is not None


class Service:
    """Runs operations as one trusted staff identity."""

    def __init__(self, path: Path, staff_id: str, lock_timeout: float = db.LOCK_TIMEOUT_SECONDS):
        self.path = path
        self.staff_id = staff_id
        self.lock_timeout = lock_timeout

    def check_startup(self) -> Caller:
        """Refuse to start without a usable database and a known identity (R-12)."""
        try:
            conn = db.connect(self.path)
            try:
                return _resolve_caller(conn, self.staff_id)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise StartupError(
                f"No usable database at {self.path}. Run: python -m community_bridge.reset"
            ) from exc
        except AppError as exc:
            raise StartupError(exc.message) from exc

    def call(self, name: str, arguments: dict | None) -> BaseModel:
        """Every call takes this path, so checks always run in the order the spec gives."""
        operation = OPERATIONS[name]
        conn = db.connect(self.path, self.lock_timeout)
        try:
            with db.transaction(conn, write=operation.writes):
                caller = _resolve_caller(conn, self.staff_id)
                if operation.writes and caller.role != operation.role:
                    raise AppError("FORBIDDEN", f"Only the {operation.role} role can use {name}.")
                args = _validate(operation.input, arguments)
                return operation.run(conn, caller, args)
        finally:
            conn.close()


def _resolve_caller(conn: sqlite3.Connection, staff_id: str) -> Caller:
    row = conn.execute("SELECT id, nonprofit_id, role FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if row is None:
        raise AppError("UNAUTHENTICATED", "The configured staff identity is not recognized.")
    return Caller(row["id"], row["nonprofit_id"], row["role"])


def _validate(model: type[BaseModel], arguments: dict | None) -> BaseModel:
    try:
        return model.model_validate(arguments or {})
    except ValidationError as exc:
        fields = [
            {"field": ".".join(map(str, e["loc"])) or "arguments", "problem": e["msg"]}
            for e in exc.errors(include_url=False, include_input=False, include_context=False)
        ]
        raise AppError("INVALID_INPUT", "Some arguments are not valid.", {"fields": fields}) from exc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# --- Lookups. Every query filters by the caller's nonprofit (R-11) ---


def _find(conn, caller: Caller, table: str, record_id: str) -> None:
    """`table` is always a literal from this file, never caller input."""
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE nonprofit_id = ? AND id = ?", (caller.nonprofit_id, record_id)
    ).fetchone()
    if row is None:
        raise _not_found(table)


def _not_found(table: str) -> AppError:
    # Same answer for "does not exist" and "belongs to another nonprofit".
    return AppError("NOT_FOUND", f"No such {table.removesuffix('s')}.")


_REQUEST_SQL = """
    SELECT r.*, p.name AS participant_name, f.name AS fund_name,
           pay.recorded_by AS paid_by, pay.recorded_at AS paid_at
    FROM requests r
    JOIN participants p ON p.id = r.participant_id
    JOIN funds f ON f.id = r.fund_id
    LEFT JOIN payments pay ON pay.request_id = r.id
    WHERE r.nonprofit_id = ?"""


def _to_request(row: sqlite3.Row) -> m.Request:
    return m.Request(
        id=row["id"],
        status=row["status"],
        participant=m.Ref(id=row["participant_id"], name=row["participant_name"]),
        fund=m.Ref(id=row["fund_id"], name=row["fund_name"]),
        purpose=row["purpose"],
        amount=format_usd(row["amount_cents"]),
        created_by=row["created_by"],
        created_at=row["created_at"],
        decided_by=row["decided_by"],
        decided_at=row["decided_at"],
        decision_reason=row["decision_reason"],
        paid_by=row["paid_by"],
        paid_at=row["paid_at"],
    )


def _get_request_row(conn, caller: Caller, request_id: str) -> sqlite3.Row:
    row = conn.execute(f"{_REQUEST_SQL} AND r.id = ?", (caller.nonprofit_id, request_id)).fetchone()
    if row is None:
        raise _not_found("requests")
    return row


def _write_result(conn, caller: Caller, request_id: str, already_applied: bool) -> m.WriteResult:
    row = _get_request_row(conn, caller, request_id)
    return m.WriteResult(request=_to_request(row), already_applied=already_applied)


def _balances(conn, caller: Caller, fund_id: str | None = None) -> list[dict]:
    """Balances are always calculated from requests, never stored (R-07)."""
    rows = conn.execute(
        """
        SELECT f.id, f.name, f.allocated_cents AS allocated,
               COALESCE(SUM(CASE WHEN r.status = 'approved' THEN r.amount_cents END), 0) AS committed,
               COALESCE(SUM(CASE WHEN r.status = 'paid'     THEN r.amount_cents END), 0) AS paid
        FROM funds f LEFT JOIN requests r ON r.fund_id = f.id
        WHERE f.nonprofit_id = ? AND (? IS NULL OR f.id = ?)
        GROUP BY f.id ORDER BY f.name, f.id""",
        (caller.nonprofit_id, fund_id, fund_id),
    ).fetchall()
    if fund_id is not None and not rows:
        raise _not_found("funds")
    return [{**dict(r), "available": r["allocated"] - r["committed"] - r["paid"]} for r in rows]


# --- Reads ---


def _list_names(conn, caller: Caller, table: str, page: m.Page, query: str | None = None):
    where = "WHERE nonprofit_id = ? AND (? IS NULL OR instr(lower(name), lower(?)) > 0)"
    params = (caller.nonprofit_id, query, query)
    total = conn.execute(f"SELECT COUNT(*) FROM {table} {where}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT id, name FROM {table} {where} ORDER BY name, id LIMIT ? OFFSET ?",
        (*params, page.limit, page.offset),
    )
    return [m.Ref(id=r["id"], name=r["name"]) for r in rows], total


def list_participants(conn, caller: Caller, args: m.ListParticipantsInput):
    participants, total = _list_names(conn, caller, "participants", args, args.query)
    return m.ParticipantsOutput(participants=participants, total=total)


def list_funds(conn, caller: Caller, args: m.ListFundsInput):
    funds, total = _list_names(conn, caller, "funds", args)
    return m.FundsOutput(funds=funds, total=total)


def get_funding_summary(conn, caller: Caller, args: m.FundingSummaryInput):
    return m.FundingSummaryOutput(
        funds=[
            m.FundSummary(
                fund_id=b["id"],
                name=b["name"],
                allocated=format_usd(b["allocated"]),
                committed=format_usd(b["committed"]),
                paid=format_usd(b["paid"]),
                available=format_usd(b["available"]),
            )
            for b in _balances(conn, caller, args.fund_id)
        ]
    )


def get_request(conn, caller: Caller, args: m.RequestIdInput):
    return m.RequestOutput(request=_to_request(_get_request_row(conn, caller, args.request_id)))


def list_requests(conn, caller: Caller, args: m.ListRequestsInput):
    sql, params = _REQUEST_SQL, [caller.nonprofit_id]
    for column in ("status", "fund_id", "participant_id"):
        value = getattr(args, column)
        if value is not None:
            sql += f" AND r.{column} = ?"
            params.append(value)
    total = conn.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
    rows = conn.execute(f"{sql} ORDER BY r.seq DESC LIMIT ? OFFSET ?", (*params, args.limit, args.offset))
    return m.RequestsOutput(requests=[_to_request(r) for r in rows], total=total)


# --- Writes. Each runs inside one BEGIN IMMEDIATE transaction ---


def create_request(conn, caller: Caller, args: m.CreateRequestInput):
    """R-01. Reserves nothing, so the fund's balance is not checked here."""
    _find(conn, caller, "participants", args.participant_id)
    _find(conn, caller, "funds", args.fund_id)
    wanted = (args.participant_id, args.fund_id, args.purpose, parse_usd(args.amount))

    existing = conn.execute(
        "SELECT * FROM requests WHERE created_by = ? AND idempotency_key = ?",
        (caller.staff_id, args.idempotency_key),
    ).fetchone()
    if existing:
        stored = tuple(existing[c] for c in ("participant_id", "fund_id", "purpose", "amount_cents"))
        if stored != wanted:
            raise AppError(
                "IDEMPOTENCY_CONFLICT",
                "This idempotency_key was already used for a request with different details.",
                {"request_id": existing["id"]},
            )
        return _write_result(conn, caller, existing["id"], already_applied=True)

    request_id = f"req-{secrets.token_hex(8)}"
    conn.execute(
        """INSERT INTO requests (id, nonprofit_id, participant_id, fund_id, purpose, amount_cents,
                                 status, idempotency_key, created_by, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
        (request_id, caller.nonprofit_id, *wanted, args.idempotency_key, caller.staff_id, _now()),
    )
    return _write_result(conn, caller, request_id, already_applied=False)


REQUIRED_STATE = {"approved": "pending", "rejected": "pending", "paid": "approved"}


def _needs_change(row: sqlite3.Row, target: str) -> bool:
    """False for a repeat of an action already done (R-09). Raises if the move is not allowed."""
    if row["status"] == target:
        return False
    if row["status"] != REQUIRED_STATE[target]:
        raise AppError(
            "INVALID_STATE",
            f"A request must be {REQUIRED_STATE[target]} to become {target}; this one is {row['status']}.",
            {"status": row["status"]},
        )
    return True


def approve_request(conn, caller: Caller, args: m.RequestIdInput):
    """R-02, R-08. The balance is read while holding the write lock."""
    row = _get_request_row(conn, caller, args.request_id)
    if not _needs_change(row, "approved"):
        return _write_result(conn, caller, row["id"], already_applied=True)
    available = _balances(conn, caller, row["fund_id"])[0]["available"]
    if row["amount_cents"] > available:
        raise AppError(
            "INSUFFICIENT_FUNDS",
            "The fund does not have enough available. The request is still pending.",
            {"requested": format_usd(row["amount_cents"]), "available": format_usd(available)},
        )
    return _decide(conn, caller, row["id"], "approved", None)


def reject_request(conn, caller: Caller, args: m.RejectRequestInput):
    """R-03."""
    row = _get_request_row(conn, caller, args.request_id)
    if not _needs_change(row, "rejected"):
        return _write_result(conn, caller, row["id"], already_applied=True)
    return _decide(conn, caller, row["id"], "rejected", args.reason)


def _decide(conn, caller: Caller, request_id: str, status: str, reason: str | None):
    conn.execute(
        "UPDATE requests SET status = ?, decided_by = ?, decided_at = ?, decision_reason = ? WHERE id = ?",
        (status, caller.staff_id, _now(), reason, request_id),
    )
    return _write_result(conn, caller, request_id, already_applied=False)


def record_payment(conn, caller: Caller, args: m.RequestIdInput):
    """R-04. Moving to paid shifts the amount from committed to paid; available does not change."""
    row = _get_request_row(conn, caller, args.request_id)
    if not _needs_change(row, "paid"):
        return _write_result(conn, caller, row["id"], already_applied=True)
    conn.execute(
        "INSERT INTO payments (request_id, nonprofit_id, amount_cents, recorded_by, recorded_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (row["id"], caller.nonprofit_id, row["amount_cents"], caller.staff_id, _now()),
    )
    conn.execute("UPDATE requests SET status = 'paid' WHERE id = ?", (row["id"],))
    return _write_result(conn, caller, row["id"], already_applied=False)


OPERATIONS: dict[str, Operation] = {
    "list_participants": Operation(
        "Find participants in your nonprofit, optionally by part of their name. Any role.",
        m.ListParticipantsInput, m.ParticipantsOutput, list_participants,
    ),
    "list_funds": Operation(
        "List your nonprofit's funds and their IDs. Any role. For balances use get_funding_summary.",
        m.ListFundsInput, m.FundsOutput, list_funds,
    ),
    "get_funding_summary": Operation(
        "Show allocated, committed, paid and available USD for one fund, or for every fund. Any role.",
        m.FundingSummaryInput, m.FundingSummaryOutput, get_funding_summary,
    ),
    "create_request": Operation(
        "Submit an assistance request for an existing participant. It starts as pending and reserves no "
        "money. Case workers only.",
        m.CreateRequestInput, m.WriteResult, create_request, role="case_worker",
    ),
    "approve_request": Operation(
        "Approve a pending request and reserve its full amount. Fails if the fund does not have enough "
        "available. Cannot be undone. Program managers only.",
        m.RequestIdInput, m.WriteResult, approve_request, role="program_manager",
    ),
    "reject_request": Operation(
        "Reject a pending request, giving a reason. Balances do not change. Cannot be undone. Program managers only.",
        m.RejectRequestInput, m.WriteResult, reject_request, role="program_manager",
    ),
    "record_payment": Operation(
        "Record a simulated payment for the full amount of an approved request. Happens at most once per "
        "request. Cannot be undone. Finance only.",
        m.RequestIdInput, m.WriteResult, record_payment, role="finance",
    ),
    "get_request": Operation(
        "Get one assistance request and its status. Any role.",
        m.RequestIdInput, m.RequestOutput, get_request,
    ),
    "list_requests": Operation(
        "List your nonprofit's assistance requests, newest first, with optional filters. Any role.",
        m.ListRequestsInput, m.RequestsOutput, list_requests,
    ),
}
