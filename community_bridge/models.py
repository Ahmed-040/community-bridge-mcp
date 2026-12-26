"""Tool inputs and outputs. The published JSON schemas are generated from these (SPEC section 5)."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from .money import AMOUNT_PATTERN, parse_usd

Status = Literal["pending", "approved", "rejected", "paid"]


def _check_amount(value: str) -> str:
    parse_usd(value)
    return value


Id = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Amount = Annotated[
    str,
    StringConstraints(pattern=AMOUNT_PATTERN),
    AfterValidator(_check_amount),
    Field(description='USD as text, greater than zero, e.g. "300.00". No symbols or commas.'),
]


# --- Inputs: unknown arguments are refused, and types are never coerced ---


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Page(Input):
    limit: int = Field(50, ge=1, le=100)
    offset: int = Field(0, ge=0, le=1_000_000_000)


class ListParticipantsInput(Page):
    query: Id | None = Field(None, description="Part of a participant's name")


class ListFundsInput(Page):
    pass


class FundingSummaryInput(Input):
    fund_id: Id | None = Field(None, description="Leave out to get every fund")


class CreateRequestInput(Input):
    participant_id: Id
    fund_id: Id
    purpose: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    amount: Amount
    idempotency_key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,100}$")] = Field(
        description="A new unique value for each new request. Reuse the same value only to retry the same request."
    )


class RequestIdInput(Input):
    request_id: Id


class RejectRequestInput(RequestIdInput):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        description="Why the request is rejected"
    )


class ListRequestsInput(Page):
    status: Status | None = None
    fund_id: Id | None = None
    participant_id: Id | None = None


# --- Outputs: optional fields are left out when they have no value ---


class Ref(BaseModel):
    id: str
    name: str


class Request(BaseModel):
    id: str
    status: Status
    participant: Ref
    fund: Ref
    purpose: str
    amount: str
    created_by: str
    created_at: str
    decided_by: str | None = None
    decided_at: str | None = None
    decision_reason: str | None = None
    paid_by: str | None = None
    paid_at: str | None = None


class FundSummary(BaseModel):
    fund_id: str
    name: str
    allocated: str
    committed: str
    paid: str
    available: str


class ParticipantsOutput(BaseModel):
    participants: list[Ref]
    total: int


class FundsOutput(BaseModel):
    funds: list[Ref]
    total: int


class FundingSummaryOutput(BaseModel):
    funds: list[FundSummary]


class WriteResult(BaseModel):
    request: Request
    already_applied: bool = Field(description="True when this was a repeat and nothing changed")


class RequestOutput(BaseModel):
    request: Request


class RequestsOutput(BaseModel):
    requests: list[Request]
    total: int
