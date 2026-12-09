"""The wfc-mcp test harness: a server over the real canvas, driven in memory.

The server talks to the real canvas app over ``httpx.ASGITransport`` (or to
a real canvas over HTTP when no app is given); a slow or failing canvas is
the real app inside :class:`WrappedCanvas`, never a fake canvas. A canvas
that is down is a real closed port on this machine.
"""

from __future__ import annotations

import asyncio
import socket

import httpx
from mcp import Client

from wfc.mcp import build_server
from wfc.mcp.calls import Limits

#: Short limits so a stalled request times out in a test's time.
FAST = Limits(connect=0.5, read=0.6, long=0.6, other=0.6, margin=0.6)


class WrappedCanvas:
    """The real canvas app, with some requests held or failed.

    Args:
        app: The canvas ASGI app.
        stall: Paths whose requests never answer.
        stall_first: Whether only the first request is held (later ones pass).
        fail: Paths answered with a bare HTTP 500.
        drop: Paths whose requests the app serves but whose answers are lost:
            the connection closes instead (``httpx.RemoteProtocolError``).
        drops: How many requests to those paths are dropped before the rest pass.
        on_drop: Called after each dropped request was served (a restart, say).
        down_after: Paths whose answer is the canvas's last: once one is
            answered, the canvas goes down (:meth:`go_down`).
        stall_after: Paths whose answer is the canvas's last that answers:
            once one is answered, every later request is held unanswered.
        fail_after: Paths whose answer is the canvas's last good one: once
            one is answered, every later request gets a bare HTTP 500.

    Attributes:
        down: Set by :meth:`go_down`: from then on nothing accepts a
            connection (``httpx.ConnectError``, as a closed port answers).
    """

    def __init__(self, app, *, stall=(), stall_first=False, fail=(), drop=(), drops=1,
                 on_drop=None, down_after=(), stall_after=(), fail_after=()):
        self.app = app
        self.stall = set(stall)
        self.stall_first = stall_first
        self.fail = set(fail)
        self.drop = set(drop)
        self.drops = drops
        self.on_drop = on_drop
        self.down_after = set(down_after)
        self.stall_after = set(stall_after)
        self.fail_after = set(fail_after)
        self.seen = 0
        self.down = False
        self.stalled = False
        self.failing = False

    def go_down(self) -> None:
        """The canvas dies: every later request finds nothing listening."""
        self.down = True

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if self.down:
                raise httpx.ConnectError("nothing listens at the canvas address")
            self.seen += 1
            path = scope["path"]
            if self.stalled or (path in self.stall
                                and (not self.stall_first or self.seen == 1)):
                await asyncio.Event().wait()
            if path in self.drop and self.drops > 0:
                self.drops -= 1

                async def lost(_message):
                    return None

                await self.app(scope, receive, lost)
                if self.on_drop is not None:
                    self.on_drop()
                raise httpx.RemoteProtocolError("the connection closed before the answer")
            if self.failing or path in self.fail:
                await send({"type": "http.response.start", "status": 500,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"boom"})
                return
            if path in self.down_after:
                await self.app(scope, receive, send)
                self.go_down()
                return
            if path in self.stall_after:
                await self.app(scope, receive, send)
                self.stalled = True
                return
            if path in self.fail_after:
                await self.app(scope, receive, send)
                self.failing = True
                return
        await self.app(scope, receive, send)


def server_for(root, app=None, **kw):
    """A server for *root* over *app* (real HTTP when None), the browser never opened."""
    transport = httpx.ASGITransport(app=app) if app is not None else None
    return build_server(root, transport=transport, open_browser=False, **kw)


def run_session(server, scenario):
    """Connect an in-memory client to *server* and run ``scenario(client)``."""
    async def main():
        async with Client(server) as client:
            return await scenario(client)
    return asyncio.run(main())


def call_tools(app, root, tool_calls, **kw) -> list:
    """Call each ``(tool, arguments)`` in one session over *app*; the results in order.

    Args:
        app: The canvas app (or a :class:`WrappedCanvas` around it).
        root: The project the server is for.
        tool_calls: ``(tool name, arguments)`` pairs, called in order.
        **kw: Passed to :func:`server_for` (``limits=``, say).

    Returns:
        The tool results, one per call.
    """
    async def scenario(client):
        return [await client.call_tool(name, args) for name, args in tool_calls]
    return run_session(server_for(root, app, **kw), scenario)


def text_of(result) -> str:
    """The one text block of a tool result."""
    assert len(result.content) == 1
    return result.content[0].text


def free_port() -> int:
    """A port on 127.0.0.1 nothing listens on (closed again before it is returned)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
