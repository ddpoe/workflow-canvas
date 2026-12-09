"""Work that outlasts one request: a pipeline run and an env build.

``run`` and ``register_env`` start something that keeps going after the
request that started it. Both share three things, each in one place here:

- **The id.** wfc-mcp mints the new pipeline's or build's id before it
  sends the start, so the start can be sent again without starting twice:
  the canvas answers a repeated id with what it already started.
- **One retry.** :func:`send_once_more` sends the start once more, with the
  same id, when the connection dropped before the answer; any other
  unanswered start, a retry that fails in any way (the canvas still down,
  say) and a call whose deadline passes after the start was sent come back
  naming the id, for ``status`` to look up.
- **One wait.** :func:`wait_for_end` polls a status route until the work
  ends or the caller's ``wait_seconds`` pass, growing the call's deadline by
  that wait (``Call.extend``). A wait that fails in any way (the canvas
  down, a request unanswered, the deadline passed) opens with the start's
  notice and names the id for ``status``.

Both refusals say what failed without that failure's own advice ("try
again"), then give one piece of advice of their own, chosen by the
failure's type: the step that must come first when there is one (start the
canvas; stop what answers in its place), then ``status``.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from . import refusals
from .calls import current_call
from .canvas import Canvas, CanvasFailed, ConnectionLost, Unanswered
from .logs import logger

#: The longest a call may wait for its work to end; the rest is ``status``'s.
MOST_WAIT_SECONDS = 45.0
#: How often a wait asks whether the work has ended.
POLL_SECONDS = 0.5
#: An env build's id starts with this.
ENV_BUILD_PREFIX = "envbuild-"


# The forms below are the ones the canvas mints itself; the canvas's own
# form checks (Execution's and Environments' id rules) are the rule, and
# wfc-mcp may not import them, so a form they change is refused there.
def new_pipeline_id() -> str:
    """A new pipeline id, in the form the canvas mints (a version-4 UUID)."""
    return str(uuid.uuid4())


def new_env_build_id() -> str:
    """A new env build id, in the form the canvas mints (``envbuild-<uuid4>``)."""
    return f"{ENV_BUILD_PREFIX}{uuid.uuid4()}"


def check_wait(tool: str, wait_seconds: float) -> None:
    """Refuse a wait the call cannot hold, before anything starts.

    Args:
        tool: The tool asked to wait.
        wait_seconds: How long it was asked to wait.

    Raises:
        ToolError: When the wait is negative or longer than
            :data:`MOST_WAIT_SECONDS`.
    """
    if not 0 <= wait_seconds <= MOST_WAIT_SECONDS:
        raise ToolError(refusals.wait_out_of_range(tool, wait_seconds, MOST_WAIT_SECONDS))


async def send_once_more(canvas: Canvas, path: str, body: dict[str, Any],
                         id_: str) -> dict[str, Any]:
    """POST a start that carries its own id; once more when the connection drops.

    Args:
        canvas: This project's canvas.
        path: The start route.
        body: The request body, carrying *id_*.
        id_: The id the start carries, named when no answer came.

    Returns:
        The route's answer.

    Raises:
        ToolError: The canvas's refusal of the first send; or, naming *id_*
            for ``status`` to look up, a first send that got no answer (a
            timeout) or a retry that failed in any way (no answer, a canvas
            still down, a refusal): the first send may have started it.
    """
    call = current_call.get()
    # Find the canvas first: a deadline that passes before the start goes out names no id.
    await canvas.find()
    if call is not None:
        # From here a passed deadline names the id too (calls.Calls.wrap).
        call.sent_id = id_
    try:
        try:
            response = await canvas.request("POST", path, json_body=body)
        except ConnectionLost:
            logger.info("connection lost during POST %s; sending it once more as %s", path, id_)
            try:
                response = await canvas.request("POST", path, json_body=body)
            except ToolError as exc:
                raise _unanswered_start(exc, id_) from None
    except Unanswered as exc:
        raise _unanswered_start(exc, id_) from None
    return response.json()


def _failure(exc: ToolError) -> tuple[str, str]:
    """What failed, without advice, and the step that must come first (or ``""``).

    A request that failed (:class:`CanvasFailed`) gives its fact and first
    step; the canvas's own refusal is quoted as it wrote it.
    """
    if isinstance(exc, CanvasFailed):
        return exc.fact, exc.first
    return str(exc), ""


def _unanswered_start(exc: ToolError, id_: str) -> ToolError:
    """The refusal for a start that got no answer: what failed, then the id for ``status``."""
    fact, first = _failure(exc)
    return ToolError(refusals.start_unanswered(fact, id_, first=first))


async def wait_for_end(canvas: Canvas, path: str, wait_seconds: float,
                       ended: Callable[[dict[str, Any]], bool], *, id_: str,
                       started: str) -> tuple[dict[str, Any], bool]:
    """Poll a status route until the work ends or *wait_seconds* pass.

    The call's deadline grows by *wait_seconds*; each request keeps its own
    limit. The work has started, so a wait that fails (the canvas down, a
    request unanswered, the call's deadline passed) still says so and names
    its id for ``status``: the agent must not start it again.

    Args:
        canvas: This project's canvas.
        path: The status route to GET.
        wait_seconds: The longest to wait (:func:`check_wait` already held it).
        ended: Whether a status answer says the work has ended.
        id_: The started work's id.
        started: The notice of its start, which the call's result opens with.

    Returns:
        The last status answer, and whether the work ended.

    Raises:
        ToolError: When a status request fails: the start's notice, what
            failed, and the id for ``status``.
    """
    call = current_call.get()
    if call is not None:
        call.extend(wait_seconds)
        # A deadline that passes from here opens with the start too (calls.Calls.wrap).
        call.sent_id, call.started_notice = id_, started
    until = time.monotonic() + wait_seconds
    while True:
        try:
            body = (await canvas.request("GET", path)).json()
        except ToolError as exc:
            tool = call.tool if call is not None else "this tool"
            fact, first = _failure(exc)
            raise ToolError(refusals.wait_failed(started, fact, id_, tool,
                                                 first=first)) from None
        if ended(body):
            return body, True
        left = until - time.monotonic()
        if left <= 0:
            return body, False
        await asyncio.sleep(min(POLL_SECONDS, left))
