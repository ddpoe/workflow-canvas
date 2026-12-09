"""A canvas tab's event stream, driven through the app's ASGI interface.

A tab is open while its ``GET /api/canvas/events`` stream is; the draw route
sends a tab its ``draw`` event there. Each :class:`CanvasTab` is that stream,
run in the test's own event loop, so a test can open tabs, read what a draw
sent them and answer as the browser does, while other requests go on.

Pins: the browser -- the stream is read here, not by a page.
Does not prove: what the page does with an event (the canvas's own tests).
"""

from __future__ import annotations

import asyncio
import json


class CanvasTab:
    """One canvas tab's event stream over *app*, under *tab_id*."""

    def __init__(self, app, tab_id: str) -> None:
        self.tab_id = tab_id
        self.events: asyncio.Queue = asyncio.Queue()
        self._closed = asyncio.Event()
        self._task = asyncio.create_task(self._drive(app))

    async def _drive(self, app) -> None:
        buffer = b""
        requested = False

        async def receive():
            nonlocal requested
            if not requested:
                requested = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self._closed.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal buffer
            if message["type"] == "http.response.start":
                assert message["status"] == 200, message
            elif message["type"] == "http.response.body":
                buffer += message.get("body", b"")
                while b"\n\n" in buffer:
                    frame, buffer = buffer.split(b"\n\n", 1)
                    for line in frame.decode("utf-8").splitlines():
                        if line.startswith("data: "):
                            self.events.put_nowait(json.loads(line[len("data: "):]))

        path = "/api/canvas/events"
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "http",
            "path": path, "raw_path": path.encode(),
            "query_string": f"tab={self.tab_id}".encode(), "root_path": "",
            "headers": [(b"host", b"testserver")], "client": ("testclient", 50000),
            "server": ("testserver", 80), "state": {}, "extensions": {},
        }
        await app(scope, receive, send)

    async def next_event(self, timeout: float = 10) -> dict:
        """The next event the tab received, waiting up to *timeout* seconds."""
        return await asyncio.wait_for(self.events.get(), timeout)

    async def close(self) -> None:
        """Close the tab's page: its stream ends."""
        self._closed.set()
        await asyncio.wait_for(self._task, 10)


async def open_tab(app, tab_id: str) -> CanvasTab:
    """Open a tab's stream and wait for its ``connected`` event."""
    tab = CanvasTab(app, tab_id)
    assert await tab.next_event() == {"type": "connected", "tabId": tab_id}
    return tab
