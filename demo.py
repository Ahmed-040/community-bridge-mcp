"""End-to-end MCP demonstration: python demo.py

Uses its own temporary database. Starts the real server over stdio once per
step, each time with the identity that step needs, so it also shows that data
persists between server processes.
"""

import json
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from community_bridge import db

ROOT = Path(__file__).resolve().parent


@asynccontextmanager
async def connect_as(staff_id: str, db_path: Path):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "community_bridge.server"],
        cwd=ROOT,
        env={"CB_STAFF_ID": staff_id, "CB_DB_PATH": str(db_path)},
    )
    async with Client(server) as client:
        yield client


async def call(client: Client, tool: str, **arguments) -> dict:
    result = await client.call_tool(tool, arguments)
    if result.is_error:
        return {"error": json.loads(result.content[0].text)}
    return result.structured_content


def show(title: str, data) -> None:
    print(f"\n== {title}\n{json.dumps(data, indent=2)}")


async def run(db_path: Path) -> dict:
    async with connect_as("bridge-case", db_path) as client:
        tools = (await client.list_tools()).tools
        show("Tools discovered", [t.name for t in tools])
        show("Participants", await call(client, "list_participants"))
        show("Funds", await call(client, "list_funds"))
        created = await call(
            client, "create_request",
            participant_id="bridge-p1", fund_id="bridge-rent", purpose="January rent",
            amount="300.00", idempotency_key="demo-rent-0001",
        )
        show("Case worker creates a $300 request", created)
        request_id = created["request"]["id"]
        show("Case worker tries to approve it (refused)", await call(client, "approve_request", request_id=request_id))

    async with connect_as("harbor-manager", db_path) as client:
        show("Another nonprofit's manager tries (refused)", await call(client, "approve_request", request_id=request_id))

    async with connect_as("bridge-manager", db_path) as client:
        show("Program manager approves", await call(client, "approve_request", request_id=request_id))
        show("Summary after approval", await call(client, "get_funding_summary", fund_id="bridge-rent"))

    async with connect_as("bridge-finance", db_path) as client:
        show("Finance records the payment", await call(client, "record_payment", request_id=request_id))
        show("Payment retried (nothing changes)", await call(client, "record_payment", request_id=request_id))
        summary = await call(client, "get_funding_summary", fund_id="bridge-rent")
        show("Final funding summary", summary)
    return {"tools": tools, "summary": summary}


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        db_path = Path(folder) / "demo.db"
        db.reset(db_path)
        summary = anyio.run(run, db_path)["summary"]
    expected = {"allocated": "10000.00", "committed": "0.00", "paid": "300.00", "available": "9700.00"}
    ok = expected.items() <= summary["funds"][0].items()
    print("\nDEMO PASSED" if ok else f"\nDEMO FAILED: expected {expected}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
