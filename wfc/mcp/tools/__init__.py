"""wfc-mcp's tools, each one ``async def`` registered through the call wrapper."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .builder import register_builder_tools
from .core import register_core_tools
from .drafts import register_draft_tools
from .lookup import register_lookup_tools
from .register import register_register_tools
from .runs import register_run_tools

__all__ = ["register_tools"]


def register_tools(server: MCPServer, session) -> None:
    """Register every tool wfc-mcp has on *server*.

    Args:
        server: The server.
        session: What its tools share (``wfc.mcp.server.Session``).
    """
    register_core_tools(server, session)
    register_lookup_tools(server, session)
    register_builder_tools(server, session)
    register_run_tools(server, session)
    register_register_tools(server, session)
    register_draft_tools(server, session)
