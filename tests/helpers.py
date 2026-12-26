import itertools

import pytest

from community_bridge import db
from community_bridge.errors import AppError
from community_bridge.service import Service

_keys = itertools.count()


def new_key() -> str:
    return f"test-key-{next(_keys):05d}"


class App:
    """Calls the service as any staff member, against one temporary database."""

    def __init__(self, path):
        self.path = path

    def call(self, staff_id, tool, /, **arguments) -> dict:
        return Service(self.path, staff_id).call(tool, arguments).model_dump(exclude_none=True)

    def refused(self, staff_id, tool, /, **arguments) -> AppError:
        """Assert the call fails AND that not a single stored row changed (R-14)."""
        before = self.dump()
        with pytest.raises(AppError) as caught:
            self.call(staff_id, tool, **arguments)
        assert self.dump() == before
        return caught.value

    def create(self, amount="300.00", fund_id="bridge-rent", **overrides) -> str:
        arguments = dict(
            participant_id="bridge-p1", fund_id=fund_id, purpose="Rent", amount=amount, idempotency_key=new_key()
        )
        return self.call("bridge-case", "create_request", **{**arguments, **overrides})["request"]["id"]

    def request_in(self, status: str) -> str:
        request_id = self.create()
        if status in ("approved", "paid"):
            self.call("bridge-manager", "approve_request", request_id=request_id)
        if status == "paid":
            self.call("bridge-finance", "record_payment", request_id=request_id)
        if status == "rejected":
            self.call("bridge-manager", "reject_request", request_id=request_id, reason="Not eligible")
        return request_id

    def status(self, request_id) -> str:
        return self.call("bridge-case", "get_request", request_id=request_id)["request"]["status"]

    def balance(self, fund_id="bridge-rent") -> tuple:
        fund = self.call("bridge-case", "get_funding_summary", fund_id=fund_id)["funds"][0]
        return fund["committed"], fund["paid"], fund["available"]

    def sql(self, statement, *params) -> list:
        conn = db.connect(self.path)
        try:
            return [tuple(row) for row in conn.execute(statement, params)]
        finally:
            conn.close()

    def dump(self) -> dict:
        return {table: self.sql(f"SELECT * FROM {table}") for table in db.TABLES}
