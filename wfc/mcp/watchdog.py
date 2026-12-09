"""The watchdog: a blocked event loop, and calls that run long.

Two checks, once a second while the server runs:

- **loop lag**: the one-second sleep took :data:`LAG_WARN_SECONDS` longer
  than asked, so something held the event loop; logged as a warning;
- **long call**: a call has run past ``WFC_MCP_TOOL_WATCHDOG_SECONDS``
  (60 when unset, ``0`` turns it off); logged once per call, naming the
  request it waits on and the stack of every task.
"""

from __future__ import annotations

import asyncio
import io
import os
import time

from .calls import Calls
from .logs import logger

#: The environment variable naming the long-call threshold, seconds.
TOOL_WATCHDOG_ENV_VAR = "WFC_MCP_TOOL_WATCHDOG_SECONDS"
DEFAULT_LONG_CALL_SECONDS = 60.0

#: A sleep this much later than asked means the loop was held.
LAG_WARN_SECONDS = 1.0


def long_call_seconds() -> float:
    """The long-call threshold ``WFC_MCP_TOOL_WATCHDOG_SECONDS`` names; 0 is off.

    Returns:
        Seconds; the default when the variable is unset or not a number.
    """
    raw = os.environ.get(TOOL_WATCHDOG_ENV_VAR, "").strip()
    try:
        value = float(raw) if raw else DEFAULT_LONG_CALL_SECONDS
    except ValueError:
        return DEFAULT_LONG_CALL_SECONDS
    return max(value, 0.0)


def task_stacks() -> str:
    """The stack of every task on the running loop, one block per task."""
    buffer = io.StringIO()
    for task in asyncio.all_tasks():
        buffer.write(f"--- {task.get_name()}\n")
        task.print_stack(file=buffer)
    return buffer.getvalue()


def report_long_calls(calls: Calls, long_call: float) -> None:
    """Log each call past *long_call* seconds, once per call.

    Args:
        calls: The live calls.
        long_call: The threshold; 0 checks nothing.
    """
    if not long_call:
        return
    now = time.monotonic()
    for call in calls.live():
        elapsed = now - call.started
        if call.reported or elapsed < long_call:
            continue
        call.reported = True
        if call.request is not None and call.request_started is not None:
            waiting = f"waiting on {call.request} for {now - call.request_started:.1f} s"
        else:
            waiting = "not waiting on the canvas"
        logger.warning("call %s still running after %.1f s, %s; task stacks:\n%s",
                       call.tool, elapsed, waiting, task_stacks())


async def watch(calls: Calls, *, long_call: float, interval: float = 1.0) -> None:
    """Run both checks every *interval* seconds until cancelled.

    Args:
        calls: The live calls.
        long_call: The long-call threshold, seconds; 0 is off.
        interval: Seconds between checks (shorter when the threshold is).
    """
    if long_call:
        interval = min(interval, long_call / 4)
    loop = asyncio.get_running_loop()
    while True:
        before = loop.time()
        await asyncio.sleep(interval)
        lag = loop.time() - before - interval
        if lag > LAG_WARN_SECONDS:
            logger.warning("event loop held for %.1f s", lag)
        report_long_calls(calls, long_call)
