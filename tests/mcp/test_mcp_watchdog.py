"""The watchdog: a held event loop and a call that runs long are logged."""

from __future__ import annotations

import asyncio
import contextlib
import time

from wfc.mcp.calls import Calls, current_call
from wfc.mcp.watchdog import long_call_seconds, report_long_calls, watch


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == "wfc.mcp" and r.levelname == "WARNING"]


async def _stuck_call(calls: Calls, started: asyncio.Event) -> None:
    """A tool call that sends a request and never hears back."""
    async def stuck() -> None:
        call = current_call.get()
        call.request = "GET /api/runs"
        call.request_started = time.monotonic()
        started.set()
        await asyncio.Event().wait()

    await calls.wrap(stuck, kind="read", changes=False)()


def test_a_long_call_is_logged_once_with_its_request_and_the_task_stacks(caplog):
    caplog.set_level("WARNING", logger="wfc.mcp")

    async def scenario():
        calls = Calls()
        started = asyncio.Event()
        task = asyncio.create_task(_stuck_call(calls, started), name="stuck-call")
        await started.wait()
        await asyncio.sleep(0.05)
        report_long_calls(calls, long_call=0.01)
        report_long_calls(calls, long_call=0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "call stuck still running after" in warnings[0]
    assert "waiting on GET /api/runs for" in warnings[0]
    assert "--- stuck-call" in warnings[0]


def test_a_held_event_loop_is_logged(caplog):
    caplog.set_level("WARNING", logger="wfc.mcp")

    async def scenario():
        watcher = asyncio.create_task(watch(Calls(), long_call=0, interval=0.05))
        await asyncio.sleep(0.1)
        time.sleep(1.3)  # holds the loop, as a blocking call in a tool would
        await asyncio.sleep(0.2)
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher

    asyncio.run(scenario())
    assert any(w.startswith("event loop held for") for w in _warnings(caplog))


def test_a_watchdog_setting_of_zero_turns_the_long_call_check_off(caplog, monkeypatch):
    monkeypatch.setenv("WFC_MCP_TOOL_WATCHDOG_SECONDS", "0")
    assert long_call_seconds() == 0
    monkeypatch.setenv("WFC_MCP_TOOL_WATCHDOG_SECONDS", "")
    assert long_call_seconds() == 60
    caplog.set_level("WARNING", logger="wfc.mcp")

    async def scenario():
        calls = Calls()
        started = asyncio.Event()
        task = asyncio.create_task(_stuck_call(calls, started))
        await started.wait()
        await asyncio.sleep(0.05)
        report_long_calls(calls, long_call=0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert _warnings(caplog) == []
