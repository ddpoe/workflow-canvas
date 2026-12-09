"""The calls in flight: each tool's deadline, its log lines and what it waits on.

Every tool is registered through :func:`register_tool` with its kind
(``read``, ``long`` for check, register and draft calls, or ``other``),
which sets its request limit (:class:`Limits`). One call wrapper:

- logs ``start``, then ``done`` or ``error`` with the last HTTP status and
  the duration;
- holds the call to its deadline, the request limit plus the margin, and
  turns a passed deadline into a ``ToolError`` naming the request the call
  was waiting on (and the id of the work it started, once it sent one, with
  the start's notice once the canvas answered it);
- lets a ``ToolError`` through as the refusal it is, and anything else
  through to the SDK, which logs its traceback once (the wrapper logs the
  error line only).

While a call runs, :data:`current_call` names its :class:`Call`, so the
canvas client reads the call's limit from it and records the request it
sends; the watchdog reads every live call from :class:`Calls`.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import refusals
from .logs import logger

Kind = Literal["read", "long", "other"]


@dataclass(frozen=True)
class Limits:
    """How long a request may take, by kind of call (seconds).

    Attributes:
        connect: Connecting to the canvas.
        read: A call that only reads.
        long: A check, register or draft call.
        other: Any other call.
        margin: A call's deadline is its request limit plus this.
    """

    connect: float = 2.0
    read: float = 15.0
    long: float = 60.0
    other: float = 30.0
    margin: float = 5.0

    def of(self, kind: Kind) -> float:
        """The request limit for *kind*."""
        return {"read": self.read, "long": self.long, "other": self.other}[kind]


@dataclass
class Call:
    """One tool call in flight.

    Attributes:
        tool: The tool's name.
        limit: Each request's limit, seconds.
        deadline: The whole call's limit, seconds.
        changes: Whether the call changes something (its timeout says the
            change may still finish).
        changed: Whether it has sent a request that changes something (or
            started the canvas); only then does a passed deadline say the
            change may still finish.
        started: ``time.monotonic()`` at the start.
        task: The task running the call.
        request: ``"METHOD /path"`` of the request in flight, or None.
        request_started: ``time.monotonic()`` when that request was sent.
        status: The last HTTP status the call received, or None.
        reported: Whether the watchdog has logged this call as long.
        timer: The wrapper's timeout holding the call to its deadline.
        sent_id: The id a start the call sent carries (a pipeline's, an env
            build's), once sent; a passed deadline names it for ``status``.
        started_notice: The notice of that start once the canvas answered it, set
            while the call waits for the work to end; a passed deadline then
            opens with it (``refusals.wait_failed``).
    """

    tool: str
    limit: float
    deadline: float
    changes: bool
    changed: bool = False
    started: float = field(default_factory=time.monotonic)
    task: asyncio.Task[Any] | None = None
    request: str | None = None
    request_started: float | None = None
    status: int | None = None
    reported: bool = False
    timer: asyncio.Timeout | None = None
    sent_id: str | None = None
    started_notice: str | None = None

    def extend(self, seconds: float) -> None:
        """Grow the call's deadline by *seconds*, for a call that waits on purpose.

        Args:
            seconds: How much longer the whole call may take.
        """
        self.deadline += seconds
        when = self.timer.when() if self.timer is not None else None
        if self.timer is not None and when is not None:
            self.timer.reschedule(when + seconds)


#: The call the running task serves, or None outside a tool call.
current_call: ContextVar[Call | None] = ContextVar("wfc_mcp_current_call", default=None)


class Calls:
    """The live calls of one server, and the limits they run under.

    Args:
        limits: The request limits by kind.
    """

    def __init__(self, limits: Limits | None = None) -> None:
        self.limits = limits or Limits()
        self._live: dict[int, Call] = {}
        self._ids = itertools.count(1)

    def live(self) -> list[Call]:
        """Every call now in flight, oldest first."""
        return list(self._live.values())

    def wrap(self, fn: Callable[..., Awaitable[Any]], *, kind: Kind,
             changes: bool) -> Callable[..., Awaitable[Any]]:
        """Wrap one tool function in the call wrapper.

        Args:
            fn: The tool's ``async def``; its signature and docstring are
                what the SDK registers.
            kind: Its kind of call, which sets its limit.
            changes: Whether it changes something.

        Returns:
            The wrapped coroutine function.
        """
        name = fn.__name__

        @functools.wraps(fn)
        async def call(**kwargs: Any) -> Any:
            limit = self.limits.of(kind)
            record = Call(tool=name, limit=limit, deadline=limit + self.limits.margin,
                          changes=changes, task=asyncio.current_task())
            key = next(self._ids)
            self._live[key] = record
            token = current_call.set(record)
            logger.info("call %s start", name)
            timer = asyncio.timeout(record.deadline)
            record.timer = timer
            try:
                async with timer:
                    result = await fn(**kwargs)
            except TimeoutError:
                if not timer.expired():
                    _log_end(record, "error", "TimeoutError (traceback logged by the SDK)")
                    raise
                fact = refusals.deadline_fact(name, record.deadline, record.request)
                if record.sent_id is not None and record.started_notice is not None:
                    text = refusals.wait_failed(record.started_notice, fact, record.sent_id,
                                                name)
                elif record.sent_id is not None:
                    text = refusals.start_unanswered(fact, record.sent_id)
                else:
                    # The change may still finish only once a change was sent.
                    text = refusals.deadline_passed(name, record.deadline, record.request,
                                                    changes=record.changed)
                _log_end(record, "error", text)
                raise ToolError(text) from None
            except ToolError as exc:
                _log_end(record, "error", str(exc))
                raise
            except Exception as exc:
                _log_end(record, "error",
                         f"{type(exc).__name__} (traceback logged by the SDK)")
                raise
            else:
                _log_end(record, "done", None)
                return result
            finally:
                current_call.reset(token)
                self._live.pop(key, None)

        return call


def _log_end(record: Call, outcome: str, detail: str | None) -> None:
    """Log a call's end: outcome, last HTTP status and duration."""
    status = record.status if record.status is not None else "-"
    ms = (time.monotonic() - record.started) * 1000
    line = f"call {record.tool} {outcome} status={status} in {ms:.0f} ms"
    if detail:
        logger.info("%s: %s", line, detail)
    else:
        logger.info("%s", line)


def register_tool(server: MCPServer, calls: Calls, fn: Callable[..., Awaitable[Any]],
                  *, kind: Kind, changes: bool = False) -> None:
    """Register *fn* as a tool: plain results, the call wrapper around it.

    Every tool goes through here, so every tool has ``structured_output``
    off (a ``str`` is one text block with no structured copy) and the same
    deadline and log lines.

    Args:
        server: The server.
        calls: The server's live calls.
        fn: The tool's ``async def``.
        kind: ``read``, ``long`` (check, register, draft) or ``other``.
        changes: Whether it changes something.
    """
    server.add_tool(calls.wrap(fn, kind=kind, changes=changes), structured_output=False)
