"""MCP stdio server: CB_STAFF_ID=bridge-case python -m community_bridge.server

Only translates between MCP and service.py. Logs go to stderr, never stdout (R-16).
"""

import json
import logging
import os
import sys

import anyio
import mcp_types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError

from . import db
from .errors import AppError, StartupError
from .service import OPERATIONS, Service

log = logging.getLogger("community_bridge")


def _tools() -> list[types.Tool]:
    return [
        types.Tool(
            name=name,
            description=op.description,
            input_schema=op.input.model_json_schema(),
            output_schema=op.output.model_json_schema(),
            annotations=types.ToolAnnotations(
                read_only_hint=not op.writes,
                # Approve, reject and pay cannot be undone, so clients may want to confirm first.
                destructive_hint=op.writes and name != "create_request",
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        for name, op in OPERATIONS.items()
    ]


def _error_result(error: AppError) -> types.CallToolResult:
    text = json.dumps(error.to_dict())
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def build_server(service: Service) -> Server:
    async def on_list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=_tools())

    async def on_call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        if params.name not in OPERATIONS:
            raise MCPError(types.INVALID_PARAMS, "Unknown tool")
        # Log who, what and the outcome only: arguments can hold personal details.
        try:
            output = await anyio.to_thread.run_sync(service.call, params.name, params.arguments)
        except AppError as error:
            log.info("%s %s -> %s", service.staff_id, params.name, error.code)
            return _error_result(error)
        except Exception:
            log.exception("%s %s -> INTERNAL", service.staff_id, params.name)
            return _error_result(AppError("INTERNAL", "Something went wrong. Nothing was changed."))
        log.info("%s %s -> ok", service.staff_id, params.name)
        data = output.model_dump(mode="json", exclude_none=True)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(data))], structured_content=data
        )

    return Server("community-bridge", version="1.0.0", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def _serve(service: Service) -> None:
    server = build_server(service)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    staff_id = os.environ.get("CB_STAFF_ID")
    try:
        if not staff_id:
            raise StartupError("CB_STAFF_ID is not set. The launcher must choose a staff identity.")
        service = Service(db.configured_path(), staff_id)
        caller = service.check_startup()
    except StartupError as exc:
        print(f"Cannot start: {exc}", file=sys.stderr)
        return 2
    log.info("Serving as %s (%s, %s)", caller.staff_id, caller.role, caller.nonprofit_id)
    anyio.run(_serve, service)
    return 0


if __name__ == "__main__":
    sys.exit(main())
