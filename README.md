# Community Bridge MCP server

A headless MCP server for submitting, approving and paying assistance requests from fixed grant funds. Python, SQLite, stdio. The behavior is defined in [SPEC.md](SPEC.md).

## Setup

Needs Python 3.11 or later. Run everything from this folder.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m community_bridge.reset
```

On macOS or Linux, activate with `source .venv/bin/activate`.

`reset` creates the database with sample data, or **erases all requests and payments** and starts again. Normal startup never does this.

## Use

| What | Command |
|---|---|
| Demonstration (own temporary database) | `python demo.py` |
| All tests | `python -m pytest` |
| Start the server | `python -m community_bridge.server`, with `CB_STAFF_ID` set |

| Nonprofit | Case worker | Program manager | Finance |
|---|---|---|---|
| Community Bridge | `bridge-case` | `bridge-manager` | `bridge-finance` |
| Harbor Relief | `harbor-case` | `harbor-manager` | `harbor-finance` |

An MCP client normally starts the server itself. Use one entry per identity, with your own paths:

```json
{
  "mcpServers": {
    "community-bridge-case-worker": {
      "command": "C:/path/to/community-bridge-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "community_bridge.server"],
      "env": { "PYTHONPATH": "C:/path/to/community-bridge-mcp", "CB_STAFF_ID": "bridge-case" }
    }
  }
}
```

`CB_DB_PATH` is optional and defaults to `data/community_bridge.db` in this folder.

## Competing approvals

Every write starts with SQLite's `BEGIN IMMEDIATE`, which takes the single write lock *before* reading the balance (`transaction` in `db.py`). A second approval waits, then sees what the first one left.

How this was verified:

- **Race:** four processes approve four $300 requests on one $500 fund at the same instant, 40 times. Exactly one succeeds each time.
- **Fixed timing:** a second approval is shown to wait while the first is uncommitted, then to be refused.
- **Breaking it on purpose:** with the lock removed in a scratch copy, the race test failed because two $300 approvals succeeded on a $500 fund.

## Requirements to code to tests

Code is in `community_bridge/`, tests in `tests/`.

| ID | Code | Tests |
|---|---|---|
| R-01 | `service.create_request` | `test_workflow`: ac01 |
| R-02 | `service.approve_request` | `test_workflow`: ac02, ac05 |
| R-03 | `service.reject_request`, `models.RejectRequestInput` | `test_workflow`: ac04, ac18, ac19 |
| R-04 | `service.record_payment`, `payments` table | `test_workflow`: ac03, ac07; `test_storage`: second payment |
| R-05 | `service.list_participants`, `list_funds` | `test_workflow`: lookups |
| R-06 | `service.get_request`, `list_requests` | `test_workflow`: list filters |
| R-07 | `service._balances`, `get_funding_summary` | `test_workflow`: ac02, ac03 |
| R-08 | `db.transaction`, `service.approve_request` | `test_competing`: ac06, second approval waits |
| R-09 | `service._needs_change`, `create_request` | `test_workflow`: ac07, ac08; `test_competing`: payments |
| R-10 | `service.Service.call`, `OPERATIONS` | `test_access_and_input`: ac10, ac15 |
| R-11 | `nonprofit_id` filters in `service`, foreign keys in `db` | `test_access_and_input`: ac11; `test_storage`: bad requests |
| R-12 | `server.main`, `service._resolve_caller` | `test_mcp`: ac12; `test_access_and_input`: ac12 |
| R-13 | `money`, `INTEGER` cents in `db` | `test_access_and_input`: ac13; `test_workflow`: ac14 |
| R-14 | rollback in `db.transaction` | every `app.refused(...)` compares the whole database before and after |
| R-15 | `reset`, `db.reset` | `test_mcp`: ac16; `test_storage`: reset |
| R-16 | `server`, `models` | `test_mcp`: ac17, output schemas, r16 |

## Test results

2026-12-26, Windows 11, Python 3.11.1, from a clean copy with a fresh environment: **105 passed, 0 failed, 0 skipped**. The test files were run in groups. `demo.py` passed.

After the version 1.2 change (required rejection reason), in the working folder: **113 passed, 0 failed, 0 skipped**, and `demo.py` passed.

Before that change, protections were also broken on purpose in scratch copies, to confirm the tests notice:

| Change | Result |
|---|---|
| No write lock | Race test failed: fund overspent |
| Lock taken only at the first write | Race test failed: approvals returned `BUSY` |
| No role check | 10 tests failed |
| No nonprofit filter on requests | 5 tests failed |
| Paid money not counted as spent | 2 tests failed |

Not run: macOS and Linux, Python versions other than 3.11, and third-party MCP clients.

## How I used AI

I read the brief on my own first and worked out the main entities and how they relate: nonprofits, staff, participants, funds, requests and payments. I then asked an AI coding agent to explain the assignment, the deliverables and an approach, and compared its answer with my own understanding before going further. The agent drafted the specification, code, tests and documentation. I approved the specification and committed it before I let it start on the code.

1. **Specification.** *What I asked:* explain in simple terms what we have to do, the deliverables and how to achieve them, then draft the specification. *Suggestion:* the brief says a payment can succeed only once but not what a retry should return. The agent proposed returning the original result marked `already_applied` instead of an error, and I accepted that. *Evidence:* the ac07 tests compare the whole database before and after a repeat and find one payment row.
2. **Implementation.** *What I asked:* build from the approved specification, which requires that competing approvals never overspend (R-08) and that the test for it is shown to fail without the protection (task T4). *Result:* the write lock is taken before the balance is read. *Evidence:* with the lock removed in a scratch copy, two $300 approvals succeeded on a $500 fund and the race test failed.
3. **Debugging.** *Context:* the first test run had one failure, `TypeError: App.refused() got multiple values for argument 'staff_id'`. *Correction:* the fault was in the AI-written test helper, not the server. Its own parameter clashed with the `staff_id` argument being tested, so the helper was changed. *Evidence:* the test then reached the server and confirmed that it refuses a `staff_id` argument.

**Gaps fixed after the build.** Once the code was written, checking it against the specification showed three cases that version 1.0 did not define: an unknown tool name, filtering a list by an ID that does not exist, and starting without a database. The agent found these. The behavior is now defined in version 1.1 of the specification, with the reason logged in section 11.

**Requirement change.** I then asked for rejection reasons to be mandatory (question Q4), so that managers are accountable and case workers can explain a refusal. The specification was updated first, then the code and tests. *Evidence:* the new tests for missing and blank reasons failed against the old code and pass against the new.

## Time, limitations and next steps

**Time spent:** about 55 minutes working with the AI agent on the specification, build and documentation, based on file and commit times. Before that I read the brief and mapped the entities on my own, which took around 30 minutes.

**Limitations**

- Identity is a trusted environment setting, suitable only for local use. SPEC section 9 covers production.
- SQLite allows one write at a time across all funds. That is fine here but not for a busy hosted service.
- There is no history beyond who created, decided and paid each request; refused attempts appear only in the log.
- Name search ignores case for English letters only.

**Next:** settle the open questions in SPEC section 10, add an audit trail that includes refused attempts, then HTTP hosting with OAuth.
