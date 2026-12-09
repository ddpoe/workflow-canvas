"""Refuse a tool call that names an argument the tool does not take.

The SDK drops unknown arguments silently, so this one middleware checks
every ``tools/call`` against the tool's registered input schema before the
SDK validates it. It returns an error result naming each unknown argument:
an exception raised in middleware would reach the client as a JSON-RPC
"Internal server error", not as a refusal. The SDK marks its middleware
hook provisional within 2.x.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from . import refusals
from .logs import logger


def refuse_unknown_arguments(server: MCPServer) -> Any:
    """The middleware for *server*: ``async (ctx, call_next)``.

    Args:
        server: The server whose tools' schemas the calls are checked against.

    Returns:
        The middleware callable.
    """

    async def middleware(ctx: Any, call_next: Any) -> Any:
        params = ctx.params
        if ctx.method != "tools/call" or ctx.request_id is None or not isinstance(params, Mapping):
            return await call_next(ctx)
        name, arguments = params.get("name"), params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, Mapping):
            return await call_next(ctx)
        schemas = {tool.name: tool.input_schema for tool in await server.list_tools()}
        schema = schemas.get(name)
        if schema is None:
            return await call_next(ctx)
        known = list((schema.get("properties") or {}).keys())
        unknown = sorted(str(key) for key in arguments if key not in known)
        if not unknown:
            return await call_next(ctx)
        text = refusals.unknown_arguments(name, unknown, known)
        logger.info("call %s refused: unknown argument(s) %s", name, ", ".join(unknown))
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)

    return middleware
