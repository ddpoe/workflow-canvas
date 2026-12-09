"""The server's own tools: ``info``, ``start_canvas`` and ``guide``."""

from __future__ import annotations

import asyncio
import time
import webbrowser
from typing import TYPE_CHECKING

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from wfc import layout

from .. import refusals
from ..calls import current_call, register_tool
from ..canvas import DEFAULT_PORT, STATUS_PATH, Canvas, WrongCanvas
from ..guide import render_guide
from ..launch import log_tail, port_of, start_canvas_process
from ..logs import logger

if TYPE_CHECKING:
    from ..server import Session

#: How often a starting canvas is asked whether it serves yet, seconds.
START_POLL_SECONDS = 0.25


async def _wait_until_serving(canvas: Canvas, process, url: str, give_up: float) -> None:
    """Wait for the started canvas to serve this project, or refuse.

    Args:
        canvas: This project's canvas.
        process: The started ``wfc canvas`` process.
        url: The address it was started for.
        give_up: ``time.monotonic()`` past which it has not started in time.

    Raises:
        ToolError: When the process exits, or does not serve in time; the
            refusal quotes the end of its log.
    """
    root = canvas.require_project()
    while True:
        found = await canvas.locate()
        if found.state == "ours":
            canvas.forget()
            return
        code = process.poll()
        if code is not None or time.monotonic() >= give_up:
            raise ToolError(refusals.start_failed(url, code, layout.canvas_log_path(root),
                                                  log_tail(root)))
        await asyncio.sleep(START_POLL_SECONDS)


def register_core_tools(server: MCPServer, session: Session) -> None:
    """Register ``info``, ``start_canvas`` and ``guide`` on *server*.

    Args:
        server: The server.
        session: What its tools share.
    """
    canvas = session.canvas

    async def info() -> str:
        """Which project this server works in, the canvas it reaches, and where it logs."""
        root = canvas.require_project()
        response = await canvas.request("GET", STATUS_PATH)
        address = await canvas.find()
        status = response.json()
        lines = [f"Project: {root}",
                 f"Canvas: {address.url} ({address.source}), serving this project."]
        if status.get("loaded"):
            lines.append(f"The canvas has the project loaded: {status.get('modules', 0)} "
                         f"modules, {status.get('runs', 0)} runs.")
        else:
            lines.append("The canvas has not loaded the project yet.")
        lines.append(f"This server's log: {layout.mcp_log_path(root)}")
        return "\n".join(lines)

    async def start_canvas() -> str:
        """Start this project's canvas (the web page where pipelines are built and watched).

        Does nothing when it is already running. Returns the canvas's address.
        """
        root = canvas.require_project()
        async with session.start_lock:
            found = await canvas.locate()
            if found.state == "ours":
                return f"The canvas for this project is already running at {found.address.url}."
            if found.state != "down":
                raise WrongCanvas.of(found, root)
            url = found.address.url
            port = port_of(url, DEFAULT_PORT)
            process = await asyncio.to_thread(start_canvas_process, root, port)
            logger.info("started wfc canvas (pid %s) for %s on port %s", process.pid, root, port)
            call = current_call.get()
            if call is not None:
                # The canvas is starting: a passed deadline says it may still finish.
                call.changed = True
            # The wait ends at the call's request limit, inside its deadline.
            give_up = (call.started + call.limit if call is not None
                       else time.monotonic() + canvas.limits.other)
            await _wait_until_serving(canvas, process, url, give_up)
        address = await canvas.find()
        text = f"Started the canvas for this project at {address.url}."
        if session.open_browser:
            opened = await asyncio.to_thread(webbrowser.open, address.url)
            if opened:
                return f"{text} It is open in the browser."
        return f"{text} Open that address in a browser to see it."

    async def guide() -> str:
        """How to work with wfc through these tools: read this first."""
        tools = await server.list_tools()
        return render_guide({tool.name: tool.description for tool in tools})

    register_tool(server, session.calls, info, kind="read")
    register_tool(server, session.calls, start_canvas, kind="other", changes=True)
    register_tool(server, session.calls, guide, kind="read")
