"""Reset, and the database's own protections if application code were wrong (R-04, R-11, R-13, R-15)."""

import sqlite3

import pytest

from community_bridge import db

ADD_REQUEST = """INSERT INTO requests (id, nonprofit_id, participant_id, fund_id, purpose, amount_cents, status,
                 idempotency_key, created_by, created_at) VALUES ('r1', 'np-bridge', ?, ?, 'x', ?, ?, 'k', 'bridge-case', 't')"""


def test_reset_is_repeatable_and_removes_requests(app):
    fresh = app.dump()
    app.request_in("paid")
    assert app.dump() != fresh
    db.reset(app.path)
    assert app.dump() == fresh


def test_connecting_never_creates_a_database(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        db.connect(tmp_path / "missing.db")
    assert not (tmp_path / "missing.db").exists()


@pytest.mark.parametrize(
    "participant, fund, cents, status",
    [
        ("harbor-p1", "bridge-rent", 100, "pending"),  # another nonprofit's participant
        ("bridge-p1", "harbor-housing", 100, "pending"),  # another nonprofit's fund
        ("bridge-p1", "bridge-rent", 0, "pending"),
        ("bridge-p1", "bridge-rent", 10.5, "pending"),  # fractions of a cent
        ("bridge-p1", "bridge-rent", 100, "unknown"),
        ("bridge-p1", "bridge-rent", 100, "approved"),  # approved by nobody
    ],
)
def test_database_refuses_bad_requests(app, participant, fund, cents, status):
    with pytest.raises(sqlite3.IntegrityError):
        app.sql(ADD_REQUEST, participant, fund, cents, status)


def test_database_refuses_a_second_payment(app):
    request_id = app.request_in("paid")
    with pytest.raises(sqlite3.IntegrityError):
        app.sql("INSERT INTO payments VALUES (?, 'np-bridge', 30000, 'bridge-finance', 't')", request_id)
