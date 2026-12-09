"""Finding this project's canvas and sending it requests.

**Where the canvas is.** ``WFC_CANVAS_URL`` when it is set (and nothing
else); otherwise the address in the project's record ``.wfc/canvas.json``,
which ``wfc canvas`` writes while it serves; otherwise the default port on
this machine. The record is read as plain JSON: a record whose canvas does
not answer counts as absent, so the default port is tried next.

**Whose canvas it is.** One ``GET /api/wfc/status`` proves a canvas answers
and names the project it serves (``projectRoot``). A canvas serving another
project, or none, is refused, naming both. The answer is kept while the
address stays the same (the same ``WFC_CANVAS_URL``, the same record), so
a tool call is one round trip; a connection that fails drops it, and the
next call looks again.

**Requests.** Every request connects within the connect limit
and reads within the limit of the call it serves. A timeout, a dropped
connection, a canvas that is down and a refusal the canvas sends each
become a ``ToolError``; the texts are :mod:`wfc.mcp.refusals`'. A request
this project's canvas did not answer with a refusal of its own is a
:class:`CanvasFailed`, which carries what failed apart from its advice, and
the step that must come first when there is one: :class:`CanvasDown` when
nothing answers, :class:`WrongCanvas` when what answers is not this
project's canvas, :class:`Unanswered` for a request sent and never answered
(a timeout, a dropped connection), :class:`ConnectionLost` for a dropped
connection, :class:`Unexplained` for an error with no message. The one
retry and the wait (:mod:`wfc.mcp.long_work`) tell them from the canvas's
refusal by type and write their own advice after the fact. A GET changes
nothing, so its timeout never says the change may still finish.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from wfc import layout

from . import refusals
from .calls import Limits, current_call
from .logs import logger

#: The environment variable that names the canvas address outright.
URL_ENV_VAR = "WFC_CANVAS_URL"

#: Where ``wfc canvas`` serves by default: wfc-mcp's one host (``start_canvas``
#: serves there too) and the port of ``wfc canvas --port``'s default in
#: ``wfc/cli.py``, which wfc-mcp may not import (R5).
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8500

#: The route that names the project a canvas serves.
STATUS_PATH = "/api/wfc/status"


@dataclass(frozen=True)
class Address:
    """A place the canvas may be, and how wfc-mcp came to look there.

    Attributes:
        url: ``http://host:port``.
        source: Where the address came from, as a refusal names it.
    """

    url: str
    source: str


@dataclass(frozen=True)
class Located:
    """What answers at the first address that answers.

    Attributes:
        address: The address, or the last one tried when none answered.
        state: ``"ours"``, ``"other"`` (another project), ``"none"`` (no
            project), ``"foreign"`` (not a wfc canvas) or ``"down"``.
        detail: The other project's root, or what made it foreign.
    """

    address: Address
    state: str
    detail: str = ""


def default_url(port: int = DEFAULT_PORT) -> str:
    """The canvas address on this machine for *port*."""
    return f"http://{DEFAULT_HOST}:{port}"


class Canvas:
    """This project's canvas, over the server's one shared ``httpx.AsyncClient``.

    Args:
        project_root: The project wfc-mcp works in, or None when none resolved.
        root_error: Why no project resolved, when none did.
        limits: The request limits (the status check is a read).
    """

    def __init__(self, project_root: Path | None, root_error: str | None = None,
                 limits: Limits | None = None) -> None:
        self.project_root = project_root
        self.root_error = root_error
        self.limits = limits or Limits()
        self.client: httpx.AsyncClient | None = None
        self._confirmed: tuple[tuple[str, str], Address] | None = None

    # -- the project ---------------------------------------------------------

    def require_project(self) -> Path:
        """The project root, or a refusal saying none resolved."""
        if self.project_root is None:
            raise ToolError(refusals.no_project(self.root_error or "no project resolved."))
        return self.project_root

    # -- where the canvas is -------------------------------------------------

    def _key(self) -> tuple[str, str]:
        """What the addresses are read from: the variable and the record's text."""
        env = os.environ.get(URL_ENV_VAR, "").strip()
        if env:
            return env, ""
        try:
            record = layout.canvas_record_path(self.require_project()).read_text(encoding="utf-8")
        except OSError:
            record = ""
        return "", record

    def addresses(self) -> list[Address]:
        """The addresses to try, in order.

        Returns:
            ``WFC_CANVAS_URL`` alone when it is set; otherwise the record's
            address (when the record can be read) and then the default port.
        """
        env, record = self._key()
        if env:
            return [Address(env.rstrip("/"), f"from {URL_ENV_VAR}")]
        found: list[Address] = []
        try:
            url = str(json.loads(record)["url"]).rstrip("/") if record else ""
        except (ValueError, KeyError, TypeError):
            url = ""
        if url:
            found.append(Address(url, "from the canvas record"))
        if url != default_url():
            found.append(Address(default_url(), "the default address"))
        return found

    async def locate(self) -> Located:
        """Ask each address in turn which project it serves; stop at the first that answers.

        Returns:
            What answers first, or ``down`` naming the last address tried.

        Raises:
            ToolError: When there is no project, or a status request times out.
        """
        ours = self.require_project()
        tried = self.addresses()
        for address in tried:
            try:
                response = await self._send(address, "GET", STATUS_PATH, limit=self.limits.read,
                                            changes=False)
            except _Unreachable:
                continue
            return _judge(address, response, ours)
        return Located(tried[-1], "down")

    async def find(self) -> Address:
        """The address of this project's canvas, checked.

        Returns:
            The address; kept while :meth:`addresses` reads the same sources.

        Raises:
            ToolError: When the canvas is down, serves another project or
                none, or is not a wfc canvas.
        """
        key = self._key()
        if self._confirmed is not None and self._confirmed[0] == key:
            return self._confirmed[1]
        found = await self.locate()
        if found.state == "down":
            raise CanvasDown.at(found.address)
        if found.state != "ours":
            raise WrongCanvas.of(found, self.require_project())
        self._confirmed = (key, found.address)
        logger.info("canvas %s (%s) serves this project", found.address.url,
                    found.address.source)
        return found.address

    def forget(self) -> None:
        """Drop the checked address, so the next call looks again."""
        self._confirmed = None

    # -- requests ------------------------------------------------------------

    async def request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                      json_body: Any = None, allow: tuple[int, ...] = (),
                      changes: bool | None = None) -> httpx.Response:
        """Send one request to this project's canvas, within the current call's limit.

        Args:
            method: ``GET``, ``POST``, ...
            path: The route path, e.g. ``/api/wfc/status``.
            params: Query parameters.
            json_body: The JSON body.
            allow: Non-2xx statuses returned as they are, for the caller to
                read, instead of raised.
            changes: Whether this request changes something; by default
                every method but ``GET`` does. A request that only plans (a
                dry run, an env build's plan) passes ``False``, so its
                timeout, and a deadline after it, never say the change may
                still finish.

        Returns:
            The response, its status 2xx or one of *allow*.

        Raises:
            ToolError: When the canvas is not this project's, does not answer
                in time, drops the connection, or refuses the request.
        """
        call = current_call.get()
        limit = call.limit if call is not None else self.limits.read
        # A GET or a plan changes nothing, whatever the call around it changes (a run's
        # status poll, register_env's plan).
        if changes is None:
            changes = method != "GET"
        changes = call is not None and call.changes and changes
        address = await self.find()
        if call is not None and changes:
            # From here a passed deadline says the change may still finish (calls.Calls.wrap).
            call.changed = True
        try:
            response = await self._send(address, method, path, limit=limit, changes=changes,
                                        params=params, json_body=json_body)
        except _Unreachable:
            self.forget()
            raise CanvasDown.at(address) from None
        if not response.is_success and response.status_code not in allow:
            raise _refusal(method, path, response)
        return response

    async def _send(self, address: Address, method: str, path: str, *, limit: float,
                    changes: bool, params: dict[str, Any] | None = None,
                    json_body: Any = None) -> httpx.Response:
        """Send one request; a canvas that cannot be reached raises :class:`_Unreachable`."""
        if self.client is None:
            raise RuntimeError("the canvas client is used outside the server's lifespan")
        call = current_call.get()
        if call is not None:
            call.request = f"{method} {path}"
            call.request_started = time.monotonic()
        timeout = httpx.Timeout(limit, connect=self.limits.connect)
        # httpx's read limit is per read; the whole request is held to it too.
        whole = asyncio.timeout(limit)
        try:
            async with whole:
                response = await self.client.request(method, address.url + path,
                                                     params=params, json=json_body,
                                                     timeout=timeout)
        except TimeoutError:
            if not whole.expired():
                raise
            raise Unanswered(refusals.timed_out(method, path, limit, changes=changes),
                             refusals.timed_out_fact(method, path, limit)) from None
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise _Unreachable() from None
        except httpx.TimeoutException:
            raise Unanswered(refusals.timed_out(method, path, limit, changes=changes),
                             refusals.timed_out_fact(method, path, limit)) from None
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
            self.forget()
            raise ConnectionLost(refusals.connection_lost(method, path, changes=changes),
                                 refusals.connection_lost_fact(method, path)) from None
        # A request that failed stays named: the call's deadline text names it.
        if call is not None:
            call.request = None
            call.request_started = None
            call.status = response.status_code
        return response


class CanvasFailed(ToolError):
    """A request this project's canvas did not answer with a refusal of its own.

    The canvas is down or is not this project's, the request timed out or
    its connection dropped, or the canvas answered an error it did not
    explain. Its text is the refusal the agent reads on its own: what
    failed, then what to do.

    Attributes:
        fact: What failed, without that advice, for a refusal that writes its
            own (``refusals.start_unanswered``, ``refusals.wait_failed``).
        first: What must be done before the canvas can answer again (start
            it; stop what answers in its place), or ``""``; that refusal
            gives it before ``status``.
    """

    def __init__(self, text: str, fact: str, first: str = "") -> None:
        super().__init__(text)
        self.fact = fact
        self.first = first


class CanvasDown(CanvasFailed):
    """Nothing answers at the canvas address: the canvas must be started first."""

    @classmethod
    def at(cls, address: Address) -> CanvasDown:
        """The refusal for *address*, where nothing answers."""
        return cls(refusals.canvas_down(address.url, address.source),
                   refusals.canvas_down_fact(address.url, address.source),
                   refusals.canvas_down_first())


class WrongCanvas(CanvasFailed):
    """What answers at the address is not this project's canvas.

    It serves another project, or none, or is not a wfc canvas.
    """

    @classmethod
    def of(cls, found: Located, ours: Path) -> WrongCanvas:
        """The refusal for *found*, a canvas that answers but is not this project's.

        A canvas that is not there is :class:`CanvasDown`'s.
        """
        url = found.address.url
        if found.state == "other":
            return cls(refusals.other_project(url, found.detail, ours),
                       refusals.other_project_fact(url, found.detail, ours),
                       refusals.other_project_first(url, found.detail))
        if found.state == "none":
            return cls(refusals.no_project_served(url, ours),
                       refusals.no_project_served_fact(url, ours),
                       refusals.no_project_served_first(url))
        return cls(refusals.not_a_canvas(url, found.detail),
                   refusals.not_a_canvas_fact(url, found.detail),
                   refusals.not_a_canvas_first(url))


class Unexplained(CanvasFailed):
    """The canvas answered an error with no message of its own."""

    @classmethod
    def of(cls, method: str, path: str, status: int) -> Unexplained:
        """The refusal for *status*, answered to *method* *path* with no explanation."""
        return cls(refusals.canvas_failed(method, path, status),
                   refusals.canvas_failed_fact(method, path, status))


class Unanswered(CanvasFailed):
    """A request was sent and got no answer: the canvas may have acted on it."""


class ConnectionLost(Unanswered):
    """The connection closed before the canvas answered; one more send may get through."""


class _Unreachable(Exception):
    """Nothing accepted the connection (the caller names the address)."""


def _judge(address: Address, response: httpx.Response, ours: Path) -> Located:
    """Classify a status answer: ours, another project's, none, or not a canvas."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if not response.is_success or not isinstance(body, dict) or "projectRoot" not in body:
        detail = (f"HTTP {response.status_code}" if not response.is_success
                  else f"{STATUS_PATH} does not name a project")
        return Located(address, "foreign", detail)
    theirs = body["projectRoot"]
    if theirs is None:
        return Located(address, "none")
    if not layout.same_path(str(theirs), ours):
        return Located(address, "other", str(theirs))
    return Located(address, "ours")


def refusal_text(method: str, path: str, response: httpx.Response) -> str:
    """A non-2xx answer as the agent reads it: the canvas's own words when it sent some.

    The refusal's ``message`` and ``hint``, with each of its ``reasons`` and
    each per-node ``refusals`` entry's message that the message does not
    already hold (as a line or inline), once each, in the canvas's order.
    """
    return str(_refusal(method, path, response))


def _refusal(method: str, path: str, response: httpx.Response) -> ToolError:
    """A non-2xx answer as the error :meth:`Canvas.request` raises (see :func:`refusal_error`)."""
    try:
        body = response.json()
    except ValueError:
        body = None
    return refusal_error(method, path, response.status_code, body)


def refusal_body_text(method: str, path: str, status: int, body: Any) -> str:
    """A refusal body as the agent reads it, wherever the canvas sent it.

    :func:`refusal_text` reads it from a non-2xx answer; a route that
    carries the refusal it would answer inside a 200 (the export's dry run)
    is read here, so both say the same thing.

    Args:
        method: The request's method.
        path: The request's route path.
        status: The status the refusal answers (or would answer) with.
        body: The refusal body, or whatever the canvas sent.

    Returns:
        The canvas's message and hint with its details, or, when the body
        holds no message, the unexplained-failure text.
    """
    return str(refusal_error(method, path, status, body))


def refusal_error(method: str, path: str, status: int, body: Any) -> ToolError:
    """A refusal body as the error raised for it.

    Args:
        method: The request's method.
        path: The request's route path.
        status: The status the refusal answers (or would answer) with.
        body: The refusal body, or whatever the canvas sent.

    Returns:
        The canvas's refusal as it wrote it (a ``ToolError``), or, when the
        body holds no message, :class:`Unexplained`, whose fact a start's or
        a wait's refusal quotes without its advice.
    """
    if not (isinstance(body, dict) and isinstance(body.get("message"), str)):
        return Unexplained.of(method, path, status)
    message, hint = body["message"], body.get("hint")
    entries = [*(body.get("reasons") or []),
               *(r.get("message") for r in body.get("refusals") or [] if isinstance(r, dict))]
    details: list[str] = []
    for entry in entries:
        # A reason the message already holds, as a line or inline, is not repeated.
        if isinstance(entry, str) and not _holds(message, entry) and entry not in details:
            details.append(entry)
    return ToolError(refusals.canvas_refused(message, hint if isinstance(hint, str) else None,
                                             details))


def _holds(message: str, entry: str) -> bool:
    """Whether *message* holds *entry* whole, not as part of a longer word or number.

    ``run 3`` is held by ``run 3 failed.`` but not by ``run 33 failed.``:
    an end of *entry* that is a letter, digit or ``_`` must not touch one
    in the message.
    """
    if not entry:
        return True
    lead = r"(?<!\w)" if re.match(r"\w", entry[0]) else ""
    trail = r"(?!\w)" if re.match(r"\w", entry[-1]) else ""
    return re.search(lead + re.escape(entry) + trail, message) is not None
