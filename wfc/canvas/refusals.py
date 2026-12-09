"""The one refusal shape every Canvas API route answers with.

A refused request is answered with a JSON body ``{kind, message, reasons,
hint}``: ``kind`` a stable token a caller can branch on, ``message`` the
sentence a person reads, ``reasons`` each separate reason (empty when the
message is the only one) and ``hint`` what to do next (``None`` when there
is nothing to add). A refusal about one node of a pipeline document (a
``wfc.contracts.refusal.Refusal``) also carries ``nodeId``, ``otherNodeId``
and ``messageParts`` as the check's refusal entries do. A route may add a
key of its own beside these (the run's ``refusals``, a colour check's
``check``).

``refuse`` is the only builder of that body: a route raises what it
returns. ``install_refusal_handlers`` makes the app answer every other
failure in the same shape, so no caller ever reads a second one: a request
that does not match a route's parameters (422 ``invalid_request``), a
FastAPI or Starlette error raised with a plain text detail, an unreachable
database (503 ``database_unreachable``), no project to serve (503
``no_project``) and, for a bug, a 500 ``internal_error``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..contracts.refusal import Refusal, refusal_entry

logger = logging.getLogger(__name__)

#: The kind a refusal raised with a plain text detail is given, by status.
_KIND_BY_STATUS = {
    400: "invalid_input", 404: "not_found", 405: "method_not_allowed",
    409: "conflict", 415: "unsupported_media_type", 422: "invalid_request",
    500: "internal_error", 503: "unavailable",
}


class NoProjectError(RuntimeError):
    """The canvas serves no project: none resolves, or none is loaded."""


class Refused(HTTPException):
    """A refusal in the one shape: the body is ``detail``, answered as it is."""


def refuse(status: int, kind: str, message: str, *, reasons: Iterable[str] = (),
           hint: str | None = None, **extra: Any) -> Refused:
    """Build a refusal for a route to raise.

    Args:
        status: The HTTP status.
        kind: The refusal's kind, a stable token.
        message: The sentence a person reads. A ``Refusal`` about a node
            brings its ``nodeId``, ``otherNodeId`` and ``messageParts``.
        reasons: Each separate reason, in order.
        hint: What to do next, or ``None``.
        **extra: Route-specific keys added beside the shape's.

    Returns:
        The ``Refused`` exception carrying the body.
    """
    body: dict[str, Any] = {"kind": kind, "message": str(message),
                            "reasons": [str(r) for r in reasons], "hint": hint}
    if isinstance(message, Refusal) and message.node_id is not None:
        entry = refusal_entry(message)
        body.update(nodeId=entry["nodeId"], otherNodeId=entry["otherNodeId"],
                    messageParts=entry["messageParts"])
    body.update(extra)
    return Refused(status_code=status, detail=body)


def _answer(refused: Refused, headers: Mapping[str, str] | None = None) -> JSONResponse:
    """The JSON response of a refusal."""
    return JSONResponse(refused.detail, status_code=refused.status_code, headers=headers)


async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Any HTTP error: a ``Refused`` as it is, a plain one given its kind by status."""
    if isinstance(exc, Refused):
        return _answer(exc, exc.headers)
    refused = refuse(exc.status_code, _KIND_BY_STATUS.get(exc.status_code, "refused"),
                     str(exc.detail))
    return _answer(refused, getattr(exc, "headers", None))


def validation_reasons(errors: Iterable[Mapping[str, Any]], *,
                       at: tuple[str, ...] = ()) -> list[str]:
    """Each validation error as one reason, ``where: what``.

    Args:
        errors: Pydantic's (or FastAPI's) validation errors, each with its
            ``loc`` and ``msg``.
        at: Where the validated value sits, put before each error's own
            location (``("body", "document")`` for a document a request
            carries in its ``document`` field).

    Returns:
        One reason per error, in order.
    """
    reasons = []
    for error in errors:
        where = ".".join(str(part) for part in (*at, *error.get("loc", ())))
        reasons.append(f"{where}: {error.get('msg', 'invalid')}" if where
                       else str(error.get("msg", "invalid")))
    return reasons


def invalid_request(errors: Iterable[Mapping[str, Any]], *,
                    at: tuple[str, ...] = ()) -> Refused:
    """The 422 ``invalid_request`` refusal of a request that does not match what a route takes.

    The app answers it for a request FastAPI cannot read; a route raises
    it for a part of the request it validates itself (the draw's
    ``document``), so both read the same.

    Args:
        errors: The validation errors, each with its ``loc`` and ``msg``.
        at: Where the validated value sits in the request (see
            :func:`validation_reasons`).

    Returns:
        The ``Refused`` exception carrying the body.
    """
    reasons = validation_reasons(errors, at=at)
    return refuse(
        422, "invalid_request",
        "The request does not match what this route takes: "
        + (reasons[0] if reasons else "it could not be read") + ".",
        reasons=reasons, hint="Fix each field named in reasons, then send it again.")


async def _invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """A request that does not match the route's parameters: one reason per field."""
    return _answer(invalid_request(exc.errors()))


async def _no_project(_request: Request, exc: NoProjectError) -> JSONResponse:
    """No project to serve: a 503 naming how to start the canvas in one."""
    return _answer(refuse(
        503, "no_project", str(exc),
        hint="Start the canvas inside a wfc project: `wfc canvas` from the project folder."))


async def _database_unreachable(_request: Request, exc: Exception) -> JSONResponse:
    """The project's database cannot be reached: a 503, never a 500.

    Persistence's ``DatabaseUnreachableError`` is the condition's one name
    (Execution's, raised before a launch, is a kind of it); its message
    names the database with the password masked.
    """
    return _answer(refuse(
        503, "database_unreachable", str(exc),
        hint="Check that the project's database can be reached "
             "(DATABASE_URL, if set), then try again."))


async def _internal_error(_request: Request, exc: Exception) -> JSONResponse:
    """A bug: logged with its traceback, answered as a 500 in the same shape."""
    logger.error("Unhandled error in a Canvas API route", exc_info=exc)
    return _answer(refuse(
        500, "internal_error", f"The canvas server failed: {type(exc).__name__}: {exc}",
        hint="This is a bug in wfc; the canvas server's log has the traceback."))


def install_refusal_handlers(app: FastAPI) -> None:
    """Make every failure the app answers take the one refusal shape.

    Args:
        app: The Canvas API app.
    """
    from ..persistence import DatabaseUnreachableError

    # Starlette's stub types every handler's exception as plain Exception,
    # though it calls each one only with the class it is registered for.
    app.add_exception_handler(StarletteHTTPException, _http_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _invalid_request)  # type: ignore[arg-type]
    app.add_exception_handler(NoProjectError, _no_project)  # type: ignore[arg-type]
    app.add_exception_handler(DatabaseUnreachableError, _database_unreachable)
    app.add_exception_handler(Exception, _internal_error)
