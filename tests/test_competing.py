"""Competing writes (AC-06, R-08, R-09)."""

import multiprocessing
import threading

import pytest

from community_bridge import db
from community_bridge.errors import AppError
from community_bridge.service import Service

WORKERS, ROUNDS = 4, 40


def _worker(path, staff_id, tool, request_ids, barrier, results):
    """One OS process. The barrier releases every worker at the same moment in each round."""
    service = Service(path, staff_id)
    for round_number, request_id in enumerate(request_ids):
        barrier.wait(timeout=30)
        try:
            result = service.call(tool, {"request_id": request_id})
            outcome = "repeat" if result.already_applied else "applied"
        except AppError as error:
            outcome = error.code
        except Exception as error:
            outcome = repr(error)
        results.put((round_number, outcome))


def _race(path, staff_id, tool, ids_per_worker) -> list[list[str]]:
    """Returns the sorted outcomes of each round."""
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(len(ids_per_worker)), context.Queue()
    workers = [
        context.Process(target=_worker, args=(path, staff_id, tool, ids, barrier, results), daemon=True)
        for ids in ids_per_worker
    ]
    for worker in workers:
        worker.start()
    rounds = [[] for _ in ids_per_worker[0]]
    for _ in range(len(ids_per_worker) * len(rounds)):
        number, outcome = results.get(timeout=45)
        rounds[number].append(outcome)
    for worker in workers:
        worker.join(timeout=10)
    return [sorted(outcomes) for outcomes in rounds]


def test_ac06_competing_approvals_cannot_overspend(app):
    """Each round: 4 processes approve 4 different $300 requests on one $500 fund."""
    funds = [f"race-{n}" for n in range(ROUNDS)]
    for fund in funds:
        app.sql("INSERT INTO funds VALUES (?, 'np-bridge', 'Race', 50000)", fund)
    ids = [[app.create("300.00", fund) for fund in funds] for _ in range(WORKERS)]

    outcomes = _race(app.path, "bridge-manager", "approve_request", ids)

    assert outcomes == [["INSUFFICIENT_FUNDS"] * (WORKERS - 1) + ["applied"]] * ROUNDS
    for fund in funds:
        assert app.balance(fund) == ("300.00", "0.00", "200.00")


def test_competing_payments_of_one_request_pay_once(app):
    ids = [app.request_in("approved") for _ in range(10)]
    outcomes = _race(app.path, "bridge-finance", "record_payment", [ids] * WORKERS)
    assert outcomes == [["applied"] + ["repeat"] * (WORKERS - 1)] * len(ids)
    assert app.sql("SELECT COUNT(*) FROM payments") == [(len(ids),)]
    assert app.balance() == ("0.00", "3000.00", "7000.00")


def test_second_approval_waits_for_the_first_and_sees_its_result(app):
    """The same protection with the timing fixed by hand, so it does not depend on luck."""
    first, second = app.create("300.00", "bridge-transit"), app.create("300.00", "bridge-transit")
    outcome = []

    def approve_second():
        try:
            app.call("bridge-manager", "approve_request", request_id=second)
            outcome.append("applied")
        except AppError as error:
            outcome.append(error.code)

    conn = db.connect(app.path)
    try:
        with db.transaction(conn, write=True):
            conn.execute(
                "UPDATE requests SET status = 'approved', decided_by = 'bridge-manager' WHERE id = ?", (first,)
            )
            thread = threading.Thread(target=approve_second)
            thread.start()
            thread.join(timeout=0.5)
            assert outcome == []  # still waiting for the lock
        thread.join(timeout=10)
    finally:
        conn.close()
    assert outcome == ["INSUFFICIENT_FUNDS"]


def test_lock_timeout_is_reported_as_busy_and_is_safe_to_retry(app):
    request_id = app.create()
    impatient = Service(app.path, "bridge-manager", lock_timeout=0.1)
    conn = db.connect(app.path)
    try:
        with db.transaction(conn, write=True):
            with pytest.raises(AppError) as caught:
                impatient.call("approve_request", {"request_id": request_id})
        assert caught.value.code == "BUSY"
        assert app.status(request_id) == "pending"
        assert impatient.call("approve_request", {"request_id": request_id}).already_applied is False
    finally:
        conn.close()
