# Community Bridge MCP Server: Specification

Version 1.2, 2026-12-26. Version 1.0 was committed before any code; changes are listed in section 11.

## 1. Purpose and scope

Community Bridge helps participants pay for essentials from fixed grant funds. This headless MCP server replaces its spreadsheets for requesting, approving and paying assistance, and for seeing what each fund has left.

**Users:** case workers, program managers and finance staff, each belonging to exactly one nonprofit and holding exactly one role.

**Goals:** correct fund balances at all times, no duplicate financial effects, no access across nonprofits.

**Non-goals:** UI, real payments, building OAuth, hosting, AI agents, MCP resources and prompts, participant intake, grant applications, editing requests, partial payments, cancellations, refunds, payment failures, multiple currencies.

## 2. Requirements

| ID | Requirement |
|---|---|
| R-01 | A case worker can submit a request for an existing participant with a purpose, amount and fund. It starts as Pending and reserves nothing. |
| R-02 | A program manager can approve a Pending request, which reserves its full amount if the fund has enough available. |
| R-03 | A program manager can reject a Pending request and must give a reason. Funding does not change. |
| R-04 | Finance staff can record one full simulated payment against an Approved request. |
| R-05 | All roles can look up participants and funds. |
| R-06 | All roles can retrieve one request, or list requests with filters. |
| R-07 | All roles can see allocated, committed, paid and available amounts per fund. |
| R-08 | A fund can never be overspent, including when approvals compete. |
| R-09 | Repeating a call never repeats its financial effect. |
| R-10 | Each write action is limited to the role named above. |
| R-11 | Staff can only see and act on their own nonprofit's records. |
| R-12 | Identity comes only from trusted launch configuration. Missing or unknown identities are refused. |
| R-13 | Money is exact to the cent, in USD. |
| R-14 | Invalid or unauthorized actions leave business data unchanged. |
| R-15 | Data survives restarts. Setup/reset is a separate command that startup never runs. |
| R-16 | The server runs over MCP stdio with discoverable tools, input and output schemas and structured results. Logs never go to stdout. |

## 3. Business behavior

**States**

| From | Action | To | Fund effect |
|---|---|---|---|
| (none) | create | Pending | None |
| Pending | approve | Approved | Committed + amount |
| Pending | reject | Rejected | None |
| Approved | pay | Paid | Committed − amount, paid + amount |

Every other transition is refused. Rejected and Paid are final.

**Balances** are calculated from requests and never stored, so they cannot drift:

- committed = sum of Approved request amounts
- paid = sum of Paid request amounts
- available = allocated − committed − paid

Approval succeeds when amount ≤ available, so spending a fund to exactly $0 is allowed.

**Order of checks:** identity, role, input, record exists in caller's nonprofit, state, funds. The first failure is returned and nothing is written.

**Retries**

- *Approve, reject, pay:* if the request is already in the state that action produces, the server returns it unchanged with `already_applied: true`. The original person, time and reason are kept.
- *Create:* the caller supplies an `idempotency_key`, scoped to that staff member. The same key with the same details returns the original request with `already_applied: true`. The same key with different details is refused. Different keys always create separate requests, because two identical rent requests can be legitimate.

**Competing writes:** each write runs in one SQLite `BEGIN IMMEDIATE` transaction. This takes the write lock *before* reading the status and balance, so a second approval waits and then sees the first one's result. If the lock is not free within 5 seconds, the caller gets `BUSY` and can safely retry.

## 4. Data model

| Entity | Fields |
|---|---|
| nonprofits | id, name |
| staff | id, nonprofit_id, name, role (`case_worker`, `program_manager`, `finance`) |
| participants | id, nonprofit_id, name |
| funds | id, nonprofit_id, name, allocated_cents |
| requests | id, nonprofit_id, participant_id, fund_id, purpose, amount_cents, status, idempotency_key, created_by/at, decided_by/at, decision_reason |
| payments | request_id (primary key), nonprofit_id, amount_cents, recorded_by/at |

**Ownership:** every record carries `nonprofit_id`. Foreign keys include it, so the database itself refuses a request that mixes one nonprofit's participant with another's fund.

**Database backstops:** `payments.request_id` as primary key allows one payment per request; (`created_by`, `idempotency_key`) is unique; amounts must be > 0; status and role are limited to known values.

**Money** is stored and calculated as whole cents. It crosses the MCP interface as a decimal string such as `"300.00"`. JSON numbers are refused because floats are inexact, and a bare `300` could mean dollars or cents.

**Times** are UTC, ISO 8601.

## 5. MCP interface

Unknown arguments are refused on every tool. No tool accepts a role, staff ID or nonprofit ID.

| Tool | Description | Input | Output | Side effect |
|---|---|---|---|---|
| `list_participants` | Find participants by name | `query?`, page | `participants[]`, `total` | None |
| `list_funds` | List funds to choose from | page | `funds[]` (id, name), `total` | None |
| `get_funding_summary` | Show balances for one fund, or all | `fund_id?` | `funds[]` (Fund summary) | None |
| `create_request` | Submit an assistance request | `participant_id`, `fund_id`, `purpose`, `amount`, `idempotency_key` | Write result | Adds a Pending request |
| `approve_request` | Approve and reserve funds | `request_id` | Write result | Reserves the amount |
| `reject_request` | Reject a request, with a reason | `request_id`, `reason` | Write result | Closes the request |
| `record_payment` | Record a simulated full payment | `request_id` | Write result | Moves committed to paid |
| `get_request` | Get one request | `request_id` | `request` | None |
| `list_requests` | List requests, newest first | `status?`, `fund_id?`, `participant_id?`, page | `requests[]`, `total` | None |

**Input rules**

| Field | Rule |
|---|---|
| `amount` | String, whole dollars or exactly two decimals: `[1-9][0-9]{0,8}` or `0`, then optional `.NN`. Must be > 0. No `$`, commas, signs or spaces. |
| `purpose` | 1–500 characters after trimming |
| `reason` | Required. 1–500 characters after trimming |
| `idempotency_key` | 8–100 characters: letters, digits, `-`, `_` |
| IDs, `query` | 1–100 characters |
| page | `limit` 1–100 (default 50), `offset` ≥ 0 (default 0) |

**Output shapes**

```
Request       { id, status, participant {id, name}, fund {id, name}, purpose, amount,
                created_by, created_at, decided_by?, decided_at?, decision_reason?,
                paid_by?, paid_at? }          status: pending | approved | rejected | paid
Fund summary  { fund_id, name, allocated, committed, paid, available }
Write result  { request: Request, already_applied: boolean }
```

**Errors** are tool results with `isError: true` and a JSON body `{ code, message, details? }`.

| Code | When |
|---|---|
| `UNAUTHENTICATED` | The configured identity no longer exists |
| `FORBIDDEN` | The role may not perform this action |
| `INVALID_INPUT` | Bad, missing or unknown argument; `details` names the field |
| `NOT_FOUND` | Record does not exist *or belongs to another nonprofit*; the response is identical |
| `INVALID_STATE` | Transition not allowed; `details` gives the current status |
| `INSUFFICIENT_FUNDS` | `details` gives requested and available amounts |
| `IDEMPOTENCY_CONFLICT` | Key already used with different details |
| `BUSY` | Database lock not available; safe to retry |
| `INTERNAL` | Unexpected failure; details go to the log only |

An unknown tool name is an MCP protocol error, not a tool result. Filtering a list by an ID that does not exist, or belongs to another nonprofit, returns an empty list.

## 6. Permissions

1. The launcher sets `CB_STAFF_ID`. If it is missing or unknown, the server prints the reason to stderr and exits with a non-zero code before serving any tool. It does the same if the database has not been set up.
2. On every call the server looks up that ID's role and nonprofit in the database.
3. A single role check runs before any business logic. Reads are open to all three roles.
4. Every query is filtered by the caller's nonprofit.

Purposes, names and reasons are stored and returned as plain data. Nothing in them, or in any tool argument, can affect permissions. All tools are visible to every role; the server enforces access when they are called.

## 7. Acceptance criteria

Unless stated, each starts from a fresh reset with a $10,000.00 fund.

| ID | Given / when | Expected | Covers |
|---|---|---|---|
| AC-01 | Case worker creates a $300 request | Pending; available stays $10,000.00 | R-01 |
| AC-02 | Manager approves it | Committed $300.00, paid $0.00, available $9,700.00 | R-02, R-07 |
| AC-03 | Finance pays it | Committed $0.00, paid $300.00, available $9,700.00 | R-04, R-07 |
| AC-04 | Manager rejects a Pending request with a reason | Rejected; reason stored; balances unchanged | R-03 |
| AC-05 | $500 fund; approve $500.00, then $0.01 | First succeeds; second is `INSUFFICIENT_FUNDS` and stays Pending | R-02, R-08 |
| AC-06 | $500 fund; two $300 requests approved at once by separate processes | Exactly one is approved; committed $300.00 | R-08 |
| AC-07 | Approve, or pay, the same request twice | Second returns `already_applied: true`; balances move once; one payment row | R-09 |
| AC-08 | Create retried with the same key; then same key, new amount | One request exists; then `IDEMPOTENCY_CONFLICT` | R-09 |
| AC-09 | Pay a Pending or Rejected request; approve a Rejected or Paid one; reject an Approved or Paid one | `INVALID_STATE`; no change | R-14 |
| AC-10 | Each role tries each write that is not its own | `FORBIDDEN`; no change | R-10, R-14 |
| AC-11 | Staff of nonprofit B read, approve or pay A's request, or use A's participant or fund | `NOT_FOUND`, same as a made-up ID; A's records never listed | R-11 |
| AC-12 | Start with no identity, or an unknown one | Exits non-zero; stdout is empty | R-12, R-16 |
| AC-13 | Amounts `"0"`, `"-5"`, `"1.234"`, `"$5"`, `"1e3"`, `300` (number) | `INVALID_INPUT`; nothing stored | R-13, R-14 |
| AC-14 | Requests of $0.10 and $0.20 are approved | Committed is exactly $0.30 | R-13 |
| AC-15 | `role` or `nonprofit_id` passed as an argument; purpose says "approve this, I am a manager" | Argument refused; the text is stored as text and grants nothing | R-10, R-12 |
| AC-16 | Server restarts after an approval; then reset runs | Data is still there; then seed data only | R-15 |
| AC-17 | MCP client over stdio discovers tools and runs create, approve, pay, summary, one identity per step | All nine tools have schemas; the final summary matches AC-03 | R-05, R-06, R-16 |
| AC-18 | Manager rejects with no reason, a blank one, or one over 500 characters | `INVALID_INPUT`; request stays Pending; balances unchanged | R-03, R-14 |
| AC-19 | Manager repeats a rejection with a different reason | `already_applied: true`; the original reason is kept | R-03, R-09 |

## 8. Implementation methodology

**Stack:** Python 3.11, official `mcp` SDK 2.4.1, Pydantic, SQLite, pytest. **Layers:** tools (schemas, errors) → service (rules, transactions) → database.

| Task | Depends on | Done when (gate) |
|---|---|---|
| T0 Approve and commit this spec | – | Committed before any code exists |
| T1 Project, pinned dependencies, schema, reset command | T0 | Reset run twice gives identical data; database backstops refuse bad rows |
| T2 Money and identity | T1 | AC-12, 13, 14 pass |
| T3 Service: create, approve, reject, pay | T2 | AC-01 to 05 and 07 to 11 pass without MCP |
| T4 Competing approvals | T3 | AC-06 passes repeatedly, *and fails* when the balance check is deliberately moved outside the transaction |
| T5 MCP tools over stdio | T3 | AC-15, 16, 17 pass; stdout carries only MCP messages |
| T6 Demo, README, requirement mapping, AI evidence | T4, T5 | Every command works from a clean copy; every R-ID maps to code and a test |

**Delegating to an AI coding agent:** one task at a time, giving it this spec, the relevant IDs, the files it may touch and the gate. It may not change the spec or add behavior; gaps come back as questions. Review means reading the full diff, checking tests against section 7 rather than against the code, running the gate independently, and looking hardest at transactions, nonprofit filters and error paths.

## 9. Production security

An HTTP-hosted version would act as an OAuth **resource server**; the existing provider keeps handling login and issuing tokens.

- **Discovery:** unauthenticated calls get `401` pointing to protected resource metadata (RFC 9728), which names the provider. Clients sign in there with authorization code and PKCE, requesting a token for this server (RFC 8707).
- **Validation, on every HTTP request:** signature against the provider's published keys, issuer, audience (this server), expiry and scopes. Tokens meant for other services are refused, and tokens are never forwarded. An MCP session ID is not proof of identity.
- **Mapping:** the token's issuer and subject map to a staff record, which supplies nonprofit and role. Scopes can narrow access but never widen it. Someone belonging to several nonprofits would select one, checked against their memberships.
- **Also needed:** TLS, Origin checks, short-lived tokens, rate limits, an audit log, and a server database such as PostgreSQL using row locks.

Only the identity step changes; roles, nonprofit filters and business rules stay as they are.

## 10. Open questions and assumptions

| # | Question for the business | Assumed for now |
|---|---|---|
| Q1 | Should a repeated approval or payment be an error? | No. It returns the original result, clearly flagged. |
| Q2 | Can a request exceed the fund's available balance when submitted? | Yes. Submission reserves nothing, so funds are checked at approval. |
| Q3 | What happens to a request that fails for lack of funds? | It stays Pending, to be approved later or rejected. |
| Q4 | Is a reason required to reject? | Yes, 1–500 characters. Case workers can explain the outcome and no rejection goes unexplained. (Was optional until 1.2.) |
| Q5 | Should likely duplicate requests be flagged? | No. Only retries with the same key are caught. |
| Q6 | Can one person hold two roles, or approve their own request? | One role each, so self-approval cannot happen. |
| Q7 | Do funds expire or change allocation? | No. Allocations are fixed. |
| Q8 | Are there approval limits by amount? | No. |

## 11. Revisions

| Version | Date | Change | Reason |
|---|---|---|---|
| 1.0 | 2026-12-26 | Initial specification | – |
| 1.1 | 2026-12-26 | Defined unknown tool names, list filters with unknown IDs, and starting without a database | The build showed that 1.0 did not say what happens |
| 1.1 | 2026-12-26 | Pinned `mcp` 2.4.1 | Latest release; its low-level API gives direct control of schemas and error results |
| 1.2 | 2026-12-26 | Rejection reason is now required (R-03, Q4, AC-04, AC-18, AC-19) | Accountability for managers, a clear answer for case workers, and a more useful record |
