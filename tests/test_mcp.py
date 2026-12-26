"""End to end through a real MCP client and server process over stdio (AC-12, AC-16, AC-17, R-16)."""

import json
import os
import subprocess
import sys

import anyio
import mcp_types as types
import pytest
from jsonschema import Draft202012Validator
from mcp.shared.exceptions import MCPError

import demo

ROOT = demo.ROOT


def run_module(module, db_path, staff_id=None, stdin=""):
    env = {k: v for k, v in os.environ.items() if k != "CB_STAFF_ID"} | {"CB_DB_PATH": str(db_path)}
    if staff_id is not None:
        env["CB_STAFF_ID"] = staff_id
    return subprocess.run(
        [sys.executable, "-m", module], cwd=ROOT, env=env, input=stdin, capture_output=True, text=True, timeout=30
    )


def test_ac17_full_workflow_through_mcp(app):
    result = anyio.run(demo.run, app.path)
    assert {t.name for t in result["tools"]} == {
        "list_participants", "list_funds", "get_funding_summary", "create_request", "approve_request",
        "reject_request", "record_payment", "get_request", "list_requests",
    }
    for tool in result["tools"]:
        assert tool.description
        Draft202012Validator.check_schema(tool.input_schema)
        Draft202012Validator.check_schema(tool.output_schema)
        assert tool.input_schema["additionalProperties"] is False
    reject = next(t for t in result["tools"] if t.name == "reject_request")
    assert reject.input_schema["required"] == ["request_id", "reason"]
    assert result["summary"]["funds"] == [
        {
            "fund_id": "bridge-rent", "name": "Rent Relief Fund",
            "allocated": "10000.00", "committed": "0.00", "paid": "300.00", "available": "9700.00",
        }
    ]


def test_errors_and_every_output_schema_through_mcp(app):
    pending = app.create()

    async def scenario():
        async with demo.connect_as("bridge-manager", app.path) as client:
            schemas = {t.name: t.output_schema for t in (await client.list_tools()).tools}
            calls = {
                "list_participants": {}, "list_funds": {}, "get_funding_summary": {}, "list_requests": {},
                "get_request": {"request_id": pending}, "reject_request": {"request_id": pending, "reason": "Test"},
            }
            for name, arguments in calls.items():
                result = await client.call_tool(name, arguments)
                assert not result.is_error
                Draft202012Validator(schemas[name]).validate(result.structured_content)
                assert json.loads(result.content[0].text) == result.structured_content

            refused = await client.call_tool("approve_request", {"request_id": pending, "role": "finance"})
            assert refused.is_error
            assert json.loads(refused.content[0].text)["code"] == "INVALID_INPUT"

            with pytest.raises(MCPError) as caught:
                await client.call_tool("drop_everything", {})
            assert caught.value.code == types.INVALID_PARAMS

    anyio.run(scenario)


def test_unexpected_failure_hides_details_from_the_caller(app):
    async def scenario():
        async with demo.connect_as("bridge-case", app.path) as client:
            app.sql("ALTER TABLE funds RENAME TO broken")
            result = await client.call_tool("list_funds", {})
            assert result.is_error
            assert json.loads(result.content[0].text) == {
                "code": "INTERNAL", "message": "Something went wrong. Nothing was changed.",
            }

    anyio.run(scenario)


@pytest.mark.parametrize("staff_id", [None, "", "nobody"])
def test_ac12_missing_or_unknown_identity_stops_startup(app, staff_id):
    result = run_module("community_bridge.server", app.path, staff_id)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "Cannot start" in result.stderr


def test_startup_does_not_create_or_seed_a_database(tmp_path):
    path = tmp_path / "missing.db"
    result = run_module("community_bridge.server", path, "bridge-case")
    assert result.returncode == 2
    assert "community_bridge.reset" in result.stderr
    assert not path.exists()


def test_ac16_restart_keeps_data_and_reset_clears_it(app):
    request_id = app.request_in("approved")

    async def total():
        async with demo.connect_as("bridge-case", app.path) as client:
            listed = await demo.call(client, "list_requests")
            return [(r["id"], r["status"]) for r in listed["requests"]]

    assert anyio.run(total) == [(request_id, "approved")]
    assert run_module("community_bridge.reset", app.path).returncode == 0
    assert anyio.run(total) == []


def test_r16_stdout_carries_only_mcp_messages(app):
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "raw", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_funds", "arguments": {}}},
    ]
    process = subprocess.Popen(
        [sys.executable, "-m", "community_bridge.server"], cwd=ROOT, text=True,
        env=os.environ | {"CB_DB_PATH": str(app.path), "CB_STAFF_ID": "bridge-case"},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        lines = []
        for message in messages:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            if "id" in message:
                lines.append(process.stdout.readline())
        rest, logs = process.communicate(timeout=15)
    finally:
        process.kill()
    replies = [json.loads(line) for line in lines + rest.splitlines()]
    assert [r["id"] for r in replies] == [1, 2]
    assert all(r["jsonrpc"] == "2.0" for r in replies)
    assert "list_funds -> ok" in logs
