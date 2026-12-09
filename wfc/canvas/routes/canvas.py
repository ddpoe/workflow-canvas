"""Canvas routes: the open tabs, their event stream, the agent's draw and the agent settings.

Every canvas tab has an id it keeps in ``sessionStorage``. It pushes its
Builder (pipeline, selection, stamp) under that id
(``PUT /api/canvas/tabs/{tab_id}``) and listens on
``GET /api/canvas/events?tab=<id>``; a tab is open while that stream is.
The active tab ("the Builder") is the open tab that pushed or connected
last. ``GET /api/canvas/builder`` reads it; ``POST /api/canvas/draw`` checks
a pipeline, holds it and sends it to a tab, then waits for the tab's answer
(``POST /api/canvas/draws/{draw_id}/answer``). The user's agent settings are
read and set through ``/api/canvas/settings``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Literal

from axiom_annotations import AutoStep, Step, workflow
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from ... import layout
from ..models import PipelineInput, Refusal
from ..refusals import invalid_request, refuse, validation_reasons
from ..state import (
    CanvasTab,
    DrawAlreadyAnswered,
    DrawNotFound,
    TabNotOpen,
    _canvas_tabs,
    _server_project_root,
)
from ..user_settings import SettingsUnreadable, read_settings, write_settings

logger = logging.getLogger(__name__)

router = APIRouter()

#: The longest a draw waits for the tab's answer: under the agent's 30 s read timeout.
DRAW_WAIT_CAP_SECONDS = 25.0
#: How often an idle event stream sends a comment, so a closed page is noticed.
EVENTS_KEEPALIVE_SECONDS = 15.0

_TAB_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")

#: What the tab did with a draw.
DrawOutcome = Literal["loaded_without_asking", "loaded_from_bar",
                      "overwrote_always_allow", "dismissed"]


def _check_tab_id(tab_id: str) -> str:
    """The tab id, refused unless it is 1-100 letters, digits, ``-`` or ``_``."""
    if not _TAB_ID.match(tab_id):
        raise refuse(400, "invalid_input", f"Not a tab id: {tab_id!r}.",
                     hint="A tab id is 1-100 letters, digits, '-' or '_'.")
    return tab_id


def _no_page(address: str, tab_id: str | None):
    """The refusal for a draw or a read with no page open (or not the named tab)."""
    address = address.rstrip("/")
    if tab_id is None:
        return refuse(409, "no_canvas_page",
                      "No canvas page is open, so there is no Builder to read or draw into.",
                      hint=f"Open the canvas at {address} in a browser (call start_canvas "
                           f"if it is not running), then try again.")
    open_ids = [t.tab_id for t in _canvas_tabs.open_tabs()]
    return refuse(404, "unknown_tab", f"No open canvas tab has the id {tab_id}.",
                  reasons=[f"open tab: {t}" for t in open_ids],
                  hint="Name one of the open tabs, or leave the tab out to use the "
                       "active one.")


def _tab_body(tab: CanvasTab) -> dict[str, Any]:
    """A tab's Builder as the builder read and a draw's answer give it."""
    return {**tab.listing(), "pipeline": tab.pipeline, "selection": tab.selection,
            "stamp": tab.stamp}


# =============================================================================
# Tabs: push and the event stream
# =============================================================================


class TabPush(BaseModel):
    """A tab's Builder as it pushes it.

    Attributes:
        pipeline: The Builder's pipeline (``exportPipeline()``), or ``None``.
        selection: The selected node ids.
        stamp: The pipeline's fingerprint without positions.
    """

    pipeline: dict[str, Any] | None = None
    selection: list[str] = Field(default_factory=list)
    stamp: str | None = None


class TabPushResponse(BaseModel):
    """The push's answer: the tab, whether it is now active, and how many tabs are open."""

    tabId: str
    active: bool
    tabCount: int


@router.put("/api/canvas/tabs/{tab_id}", response_model=TabPushResponse,
            responses={400: {"model": Refusal}})
def push_tab(tab_id: str, push: TabPush):
    """Record a tab's Builder: its pipeline, selection and stamp.

    The pushing tab becomes the active tab once its page is open on the
    event stream.
    """
    _check_tab_id(tab_id)
    _canvas_tabs.push(tab_id, push.pipeline, push.selection, push.stamp)
    tabs = _canvas_tabs.open_tabs()
    return {"tabId": tab_id, "active": bool(tabs) and tabs[0].tab_id == tab_id,
            "tabCount": len(tabs)}


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@router.get("/api/canvas/events", responses={400: {"model": Refusal}})
async def canvas_events(tab: str = Query(..., description="The listening tab's id")):
    """The event stream a canvas tab listens on; the tab is open while it is.

    Sends ``{"type": "connected", "tabId"}`` first, then one
    ``{"type": "draw", ...}`` event per pipeline drawn for the tab (each draw
    the tab has not answered is sent again when it reconnects), and a
    comment line every 15 s while idle. Nothing here reads the disk or the
    database: the stream waits on its own queue, so it never holds the
    event loop.
    """
    tab_id = _check_tab_id(tab)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    async def stream():
        _canvas_tabs.subscribe(tab_id, loop, queue)
        try:
            yield _sse({"type": "connected", "tabId": tab_id})
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), EVENTS_KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(event)
        finally:
            _canvas_tabs.unsubscribe(tab_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


# =============================================================================
# The builder read
# =============================================================================


@router.get("/api/canvas/builder", responses={404: {"model": Refusal},
                                              409: {"model": Refusal}})
def read_builder(request: Request, tab: str | None = None):
    """The active tab's Builder (or the named tab's), with the other open tabs.

    Returns ``{tabId, name, lastActive, pipeline, selection, stamp,
    tabCount, otherTabs: [{tabId, name, lastActive}], lastDraw}``;
    ``lastDraw`` is ``{drawId, outcome}`` for the newest draw sent to the
    tab (``outcome`` ``None`` while the tab has not answered), or ``None``.
    409 ``no_canvas_page`` with no page open; 404 ``unknown_tab`` for a
    named tab that has none.
    """
    try:
        chosen = _canvas_tabs.open_tab(_check_tab_id(tab) if tab is not None else None)
    except TabNotOpen as exc:
        raise _no_page(str(request.base_url), tab) from exc
    tabs = _canvas_tabs.open_tabs()
    draw = _canvas_tabs.last_draw(chosen.tab_id)
    last = None
    if draw is not None:
        outcome = draw.answer.result()["outcome"] if draw.answer.done() else None
        last = {"drawId": draw.draw_id, "outcome": outcome}
    return {**_tab_body(chosen), "tabCount": len(tabs),
            "otherTabs": [t.listing() for t in tabs if t.tab_id != chosen.tab_id],
            "lastDraw": last}


# =============================================================================
# The draw
# =============================================================================


class DrawRequest(BaseModel):
    """What an agent draws: exactly one of a document, a run id or a pipeline id.

    Attributes:
        document: A whole pipeline document, replacing the Builder's.
        run_id: A run whose lineage (as History's Open lineage reads it) is drawn.
        pipeline_id: A pipeline whose editable form (as History's Open in
            Canvas reads it) is drawn.
        stamp: The stamp the agent read from the Builder; required unless
            the tab's Builder is empty.
        tab: The tab to draw into; the active tab when left out.
        wait_seconds: How long to wait for the tab's answer, capped at 25 s.
    """

    document: dict[str, Any] | None = None
    run_id: int | str | None = None
    pipeline_id: str | None = None
    stamp: str | None = None
    tab: str | None = None
    wait_seconds: float = Field(DRAW_WAIT_CAP_SECONDS, ge=0)


def _drawn_document(body: DrawRequest) -> tuple[dict[str, Any], dict[str, Any]]:
    """The document a draw names and the event fields saying where it came from.

    A run id's lineage and a pipeline id's editable form are read through
    the readers History's routes use (``wfc.canvas.pipeline_documents``),
    refusing as those routes do.
    """
    from ..pipeline_documents import editable_pipeline, lineage_pipeline

    if body.document is not None:
        return body.document, {"source": "document", "document": body.document}
    if body.run_id is not None:
        document = lineage_pipeline(str(body.run_id))
        return document, {"source": "run", "runId": str(body.run_id),
                          "document": document}
    from ...execution.pipeline_list import pipeline_running

    pipeline_id = str(body.pipeline_id)
    document = editable_pipeline(pipeline_id)
    # Execution answers whether it is running; nothing here works it out.
    return document, {"source": "pipeline", "pipelineId": pipeline_id,
                      "running": pipeline_running(pipeline_id)}


def _check_refusal(verdict: dict[str, Any], source: str):
    """The draw's refusal of a document the check refuses, in the check's words."""
    errors = list(verdict.get("errors") or [])
    message = (errors[0] if len(errors) == 1 else
               f"The check refuses this pipeline for {len(errors)} reasons, so it "
               f"was not drawn.")
    if source == "document":
        hint = "Fix what the check names (check gives the same verdict), then draw again."
    else:
        hint = ("This lineage no longer passes the check (a draft, env or sample it "
                "names may be gone since it ran), so it was not drawn. Read it with "
                "return_lineage, fix what the check names, and draw the fixed document.")
    return refuse(400, "document_refused", message, reasons=errors, hint=hint,
                  refusals=verdict.get("refusals") or [])


@router.post("/api/canvas/draw", responses={400: {"model": Refusal},
                                            404: {"model": Refusal},
                                            409: {"model": Refusal},
                                            422: {"model": Refusal}})
def draw_pipeline(body: DrawRequest, request: Request):
    """Draw a pipeline into the active (or named) canvas tab, then wait for the tab's answer.

    Answers ``{status: "answered", drawId, tabId, name, outcome, changed,
    document, stamp, tabCount, message}`` when the tab answers within
    ``wait_seconds`` (at most 25), else ``{status: "showing", drawId, tabId,
    name, tabCount, message, hint}``: the bar is showing and the user has
    not answered; ``GET /api/canvas/builder`` tells later. Both carry
    ``running``: a pipeline-id draw of a pipeline still running, which the
    tab opens to watch.

    Refusals: 400 ``invalid_input`` for not exactly one source; 409
    ``no_canvas_page`` with no page open; 404 ``unknown_tab``; 409
    ``stamp_required`` for no stamp over a non-empty Builder; the lineage
    and editable-form routes' own 404 and 422; 422 ``invalid_request`` for a
    document that is not a pipeline document, as the validate route answers
    it; 400 ``document_refused`` for a document the check refuses, its
    ``reasons`` and ``refusals`` the check's. The route runs in a worker
    thread, so its wait never holds the event loop.
    """
    try:
        return run_draw(body, str(request.base_url))
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
        logger.warning("Draw refused (%s %s): %s", exc.status_code,
                       detail.get("kind", "refused"), detail.get("message"))
        raise


@workflow(
    purpose="Draw a pipeline into an open canvas tab: take exactly one of a "
            "document, a run id or a pipeline id, refuse with no page open or "
            "with no stamp over a non-empty Builder, read a lineage or an "
            "editable form as History does, run the full check and refuse in "
            "its words, then hold the drawn pipeline, send it to the tab and "
            "wait, capped, for the tab's answer",
    inputs="The draw request (document, run_id or pipeline_id; stamp; tab; "
           "wait_seconds) and the request, for the canvas address",
    outputs="The tab's answer (its outcome and current document), or "
            "status 'showing' when the wait ends first",
    critical="Nothing reaches a tab before the check passes; the wait runs "
             "in a worker thread, never on the event loop; nothing is held "
             "when no page is open",
)
def run_draw(body: DrawRequest, address: str) -> dict[str, Any]:
    """The draw route's work: check, hold, send, wait (``draw_pipeline``'s answer).

    Args:
        body: The draw request.
        address: The canvas's address, named when no page is open.

    Returns:
        The draw route's answer.

    Raises:
        Refused: Each refusal ``draw_pipeline`` lists.
    """
    from ...execution.validation import check_document

    口 = Step(step_num=1, name="Exactly one source",
             purpose="A document, a run id or a pipeline id: one, never none or two")
    sent = [name for name in ("document", "run_id", "pipeline_id")
            if getattr(body, name) is not None]
    if len(sent) != 1:
        raise refuse(400, "invalid_input",
                     "A draw takes exactly one of document, run_id or pipeline_id; "
                     f"this one sent {' and '.join(sent) if sent else 'none'}.",
                     hint="Send a whole document, or a run id or pipeline id to "
                          "draw its lineage.")

    口 = Step(step_num=2, name="An open page",
             purpose="The named tab, or the active one; refused with no page open, "
                     "so nothing is held for later")
    try:
        tab = _canvas_tabs.open_tab(_check_tab_id(body.tab) if body.tab else None)
    except TabNotOpen as exc:
        raise _no_page(address, body.tab) from exc

    口 = Step(step_num=3, name="A stamp over a non-empty Builder",
             purpose="A draw with no stamp may land only on an empty Builder; the "
                     "tab compares a stamp it is sent with its own live one")
    if body.stamp is None and not tab.is_empty:
        raise refuse(409, "stamp_required",
                     f"The Builder in tab {tab.tab_id} holds a pipeline and this draw "
                     "sends no stamp, so it could overwrite the user's work unseen.",
                     hint="Read builder first and send the stamp it returns with the draw.")

    口 = Step(step_num=4, name="Read the document",
             purpose="A run's lineage and a pipeline's editable form through the code "
                     "History's routes use, refused as they refuse")
    document, event = _drawn_document(body)

    口 = Step(step_num=5, name="Parse the document",
             purpose="The shape the validate route takes, so the check reads one form")
    try:
        pipeline = PipelineInput.model_validate(document)
    except ValidationError as exc:
        if event["source"] == "document":
            # The agent's own document: refused as the validate route refuses it.
            raise invalid_request(exc.errors(), at=("body", "document")) from exc
        reasons = validation_reasons(exc.errors())
        raise refuse(400, "document_refused",
                     "The pipeline read for this draw is not a pipeline document: "
                     + reasons[0] + ".", reasons=reasons,
                     hint="Read it with return_lineage, fix what reasons name, and "
                          "draw the fixed document.") from exc
    from ..submission import submitted_document

    submitted = submitted_document(pipeline)

    口 = AutoStep(step_num=6, name="The full check")
    verdict = check_document(submitted, _server_project_root())

    if not verdict["valid"]:
        raise _check_refusal(verdict, event["source"])

    口 = Step(step_num=7, name="Hold and send",
             purpose="The server holds the drawn pipeline and sends the tab its draw "
                     "event, with the stamp the agent read")
    draw = _canvas_tabs.send_draw(tab.tab_id, {"type": "draw", **event,
                                               "stamp": body.stamp})
    logger.info("Draw %s (%s) sent to tab %s", draw.draw_id, event["source"], tab.tab_id)

    口 = Step(step_num=8, name="Wait for the answer",
             purpose="Up to wait_seconds, capped below the agent's read timeout, in "
                     "this worker thread; past it the bar is showing, and the "
                     "wait's end is decided under the table's lock, so an answer "
                     "then is either returned or reported late",
             critical="Never loads on the user's behalf")
    wait = min(body.wait_seconds, DRAW_WAIT_CAP_SECONDS)
    tab_count = len(_canvas_tabs.open_tabs())
    running = bool(event.get("running"))
    answer = _canvas_tabs.wait_answer(draw, wait)
    if answer is None:
        logger.info("Draw %s waited out after %.1f s: the bar is showing in tab %s",
                    draw.draw_id, wait, tab.tab_id)
        return {"status": "showing", "drawId": draw.draw_id, "tabId": tab.tab_id,
                "name": tab.name, "tabCount": tab_count, "running": running,
                "message": "The canvas is showing the agent-drew bar and the user has "
                           "not answered yet.",
                "hint": "Read builder later to see what the user chose."}
    return {"status": "answered", "drawId": draw.draw_id, "tabId": tab.tab_id,
            "name": tab.name, "tabCount": tab_count, "running": running,
            "outcome": answer["outcome"],
            "changed": answer["changed"], "document": answer["document"],
            "stamp": answer["stamp"],
            "message": f"The user's choice: {answer['outcome'].replace('_', ' ')}."}


class DrawAnswer(BaseModel):
    """A tab's answer to a draw.

    Attributes:
        outcome: What the tab did with the draw.
        changed: True when the user had changed the Builder since the
            agent's read (the draw's stamp differed from the tab's live one).
        document: The tab's Builder pipeline after its answer.
        selection: The node ids selected after it.
        stamp: The stamp of that pipeline.
    """

    outcome: DrawOutcome
    changed: bool = False
    document: dict[str, Any] | None = None
    selection: list[str] = Field(default_factory=list)
    stamp: str | None = None


@router.post("/api/canvas/draws/{draw_id}/answer",
             responses={404: {"model": Refusal}, 409: {"model": Refusal}})
def answer_draw(draw_id: str, answer: DrawAnswer):
    """A tab's answer to a draw it was sent; its Builder is recorded as a push.

    Returns ``{drawId, outcome, late}``; ``late`` is True when the draw had
    stopped waiting (the agent was told the bar is showing). 404
    ``not_found`` for a draw this server does not hold; 409
    ``already_answered`` for one answered before.
    """
    try:
        draw = _canvas_tabs.answer(draw_id, answer.model_dump())
    except DrawNotFound as exc:
        logger.warning("Answer to draw %s refused: no such draw is held", draw_id)
        raise refuse(404, "not_found", f"No draw {draw_id} is held.") from exc
    except DrawAlreadyAnswered as exc:
        logger.warning("Answer to draw %s refused: already answered", draw_id)
        raise refuse(409, "already_answered", f"Draw {draw_id} was already answered.") from exc
    if draw.waited_out:
        logger.info("Draw %s answered late by tab %s (the agent was told the bar is "
                    "showing): %s", draw_id, draw.tab_id, answer.outcome)
    else:
        logger.info("Draw %s answered by tab %s: %s", draw_id, draw.tab_id, answer.outcome)
    _canvas_tabs.push(draw.tab_id, answer.document, answer.selection, answer.stamp)
    return {"drawId": draw_id, "outcome": answer.outcome, "late": draw.waited_out}


# =============================================================================
# The agent settings
# =============================================================================


class AgentSettings(BaseModel):
    """The user's agent settings (``~/.wfc/settings.toml``) and the file's path."""

    load_without_asking: bool
    always_allow: bool
    tidy_after_draw: bool
    path: str


class AgentSettingsChange(BaseModel):
    """The agent settings to set; one left out is unchanged."""

    load_without_asking: bool | None = None
    always_allow: bool | None = None
    tidy_after_draw: bool | None = None


def _settings_path() -> Path:
    return layout.user_settings_path(Path.home())


def _unreadable(exc: SettingsUnreadable):
    """The settings routes' refusal of a file they cannot read or change, logged."""
    logger.warning("Agent settings refused: %s", exc)
    return refuse(409, "settings_unreadable", str(exc),
                  hint="Fix the file, or delete it to go back to the defaults.")


@router.get("/api/canvas/settings", response_model=AgentSettings,
            responses={409: {"model": Refusal}})
def get_agent_settings():
    """The user's agent settings, each at its default unless the file sets it."""
    path = _settings_path()
    try:
        return {**read_settings(path), "path": str(path)}
    except SettingsUnreadable as exc:
        raise _unreadable(exc) from exc


@router.patch("/api/canvas/settings", response_model=AgentSettings,
              responses={409: {"model": Refusal}})
def set_agent_settings(change: AgentSettingsChange):
    """Set the agent settings the body names; the Builder's checkboxes call this."""
    path = _settings_path()
    try:
        values = write_settings(path, change.model_dump(exclude_none=True))
    except SettingsUnreadable as exc:
        raise _unreadable(exc) from exc
    return {**values, "path": str(path)}
