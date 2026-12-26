"""States, balances, retries and reads (AC-01 to AC-05, AC-07 to AC-09, AC-14)."""

import pytest
from helpers import new_key

MANAGER, FINANCE, CASE = "bridge-manager", "bridge-finance", "bridge-case"


def test_ac01_new_request_is_pending_and_reserves_nothing(app):
    request_id = app.create("300.00")
    assert app.status(request_id) == "pending"
    assert app.balance() == ("0.00", "0.00", "10000.00")


def test_ac02_ac03_approval_reserves_then_payment_moves_the_amount(app):
    request_id = app.create("300.00")
    app.call(MANAGER, "approve_request", request_id=request_id)
    assert app.balance() == ("300.00", "0.00", "9700.00")
    app.call(FINANCE, "record_payment", request_id=request_id)
    assert app.status(request_id) == "paid"
    assert app.balance() == ("0.00", "300.00", "9700.00")


def test_ac04_rejection_leaves_balances_unchanged(app):
    request_id = app.create()
    result = app.call(MANAGER, "reject_request", request_id=request_id, reason="Not eligible")
    assert result["request"]["status"] == "rejected"
    assert result["request"]["decision_reason"] == "Not eligible"
    assert app.balance() == ("0.00", "0.00", "10000.00")


@pytest.mark.parametrize(
    "arguments", [{}, {"reason": None}, {"reason": ""}, {"reason": " \t\n "}, {"reason": "x" * 501}],
    ids=["missing", "null", "empty", "whitespace", "too long"],
)
def test_ac18_rejection_needs_a_valid_reason(app, arguments):
    request_id = app.create()
    error = app.refused(MANAGER, "reject_request", request_id=request_id, **arguments)
    assert (error.code, error.details["fields"][0]["field"]) == ("INVALID_INPUT", "reason")
    assert app.status(request_id) == "pending"
    assert app.balance() == ("0.00", "0.00", "10000.00")


@pytest.mark.parametrize("given, stored", [("x", "x"), ("x" * 500, "x" * 500), ("  Not eligible \n", "Not eligible")])
def test_ac18_reason_limits_apply_after_trimming(app, given, stored):
    result = app.call(MANAGER, "reject_request", request_id=app.create(), reason=given)
    assert result["request"]["decision_reason"] == stored


def test_ac19_repeated_rejection_keeps_the_original_reason(app):
    request_id = app.create()
    first = app.call(MANAGER, "reject_request", request_id=request_id, reason="Not eligible")
    after_first = app.dump()
    second = app.call(MANAGER, "reject_request", request_id=request_id, reason="Something else")
    assert (first["already_applied"], second["already_applied"]) == (False, True)
    assert second["request"] == first["request"]
    assert app.dump() == after_first


def test_ac05_fund_can_reach_zero_but_not_go_below(app):
    exact, one_cent = app.create("500.00", "bridge-transit"), app.create("0.01", "bridge-transit")
    app.call(MANAGER, "approve_request", request_id=exact)
    assert app.balance("bridge-transit") == ("500.00", "0.00", "0.00")

    error = app.refused(MANAGER, "approve_request", request_id=one_cent)
    assert error.code == "INSUFFICIENT_FUNDS"
    assert error.details == {"requested": "0.01", "available": "0.00"}
    assert app.status(one_cent) == "pending"

    # Paid money must still count as spent.
    app.call(FINANCE, "record_payment", request_id=exact)
    assert app.refused(MANAGER, "approve_request", request_id=one_cent).code == "INSUFFICIENT_FUNDS"


def test_request_above_the_balance_can_still_be_submitted(app):
    assert app.status(app.create("99999.00")) == "pending"  # assumption Q2


@pytest.mark.parametrize(
    "start, staff, tool",
    [("pending", MANAGER, "approve_request"), ("approved", FINANCE, "record_payment")],
)
def test_ac07_repeating_an_action_changes_nothing(app, start, staff, tool):
    request_id = app.request_in(start)
    first = app.call(staff, tool, request_id=request_id)
    after_first = app.dump()
    second = app.call(staff, tool, request_id=request_id)
    assert (first["already_applied"], second["already_applied"]) == (False, True)
    assert second["request"] == first["request"]
    assert app.dump() == after_first


def test_ac07_retried_payment_leaves_one_payment_row(app):
    request_id = app.request_in("paid")
    for _ in range(3):
        app.call(FINANCE, "record_payment", request_id=request_id)
    assert app.sql("SELECT request_id, amount_cents FROM payments") == [(request_id, 30000)]


def test_ac08_create_retry_returns_the_original(app):
    details = dict(participant_id="bridge-p1", fund_id="bridge-rent", purpose="Rent", idempotency_key=new_key())
    first = app.call(CASE, "create_request", amount="300.00", **details)
    again = app.call(CASE, "create_request", amount="300", **details)  # same value, written differently
    assert again["already_applied"] is True
    assert again["request"]["id"] == first["request"]["id"]

    assert app.refused(CASE, "create_request", amount="301.00", **details).code == "IDEMPOTENCY_CONFLICT"
    assert app.call(CASE, "list_requests")["total"] == 1


def test_ac08_same_details_with_a_new_key_is_a_new_request(app):
    assert app.create() != app.create()


@pytest.mark.parametrize(
    "start, staff, tool",
    [
        ("pending", FINANCE, "record_payment"),
        ("rejected", FINANCE, "record_payment"),
        ("rejected", MANAGER, "approve_request"),
        ("paid", MANAGER, "approve_request"),
        ("approved", MANAGER, "reject_request"),
        ("paid", MANAGER, "reject_request"),
    ],
)
def test_ac09_every_other_transition_is_refused(app, start, staff, tool):
    request_id = app.request_in(start)
    reason = {"reason": "Test"} if tool == "reject_request" else {}
    error = app.refused(staff, tool, request_id=request_id, **reason)
    assert (error.code, error.details) == ("INVALID_STATE", {"status": start})


def test_ac14_cents_add_up_exactly(app):
    for amount in ("0.10", "0.20"):
        app.call(MANAGER, "approve_request", request_id=app.create(amount))
    assert app.balance() == ("0.30", "0.00", "9999.70")


def test_list_requests_filters_pages_and_orders_newest_first(app):
    oldest, middle = app.create(), app.create(fund_id="bridge-transit")
    newest = app.create(participant_id="bridge-p2")
    app.call(MANAGER, "reject_request", request_id=middle, reason="Test")

    def ids(**filters):
        result = app.call(FINANCE, "list_requests", **filters)
        return [r["id"] for r in result["requests"]], result["total"]

    assert ids() == ([newest, middle, oldest], 3)
    assert ids(status="pending") == ([newest, oldest], 2)
    assert ids(fund_id="bridge-transit") == ([middle], 1)
    assert ids(participant_id="bridge-p2") == ([newest], 1)
    assert ids(limit=1, offset=1) == ([middle], 3)


def test_lookups(app):
    found = app.call(FINANCE, "list_participants", query="ana")
    assert found == {"participants": [{"id": "bridge-p1", "name": "Ana Example"}], "total": 1}
    assert app.call(MANAGER, "list_participants", query="%")["total"] == 0  # not a wildcard
    assert [f["id"] for f in app.call(CASE, "list_funds")["funds"]] == ["bridge-rent", "bridge-transit"]
