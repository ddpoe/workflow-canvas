"""The Builder's tools: ``check``, ``builder``, ``return_lineage``, ``draw`` and ``reopen_lineage``.

``builder``, ``draw`` and ``reopen_lineage`` read or write the Builder, so
their results carry the multi-tab line (:func:`wfc.mcp.render.tabs_line`)
from the tab list their route returns. ``draw`` and ``reopen_lineage`` go
through the canvas's one draw route: it checks, sends the tab its draw and
waits for the user's answer; neither tool can skip the bar.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .. import refusals
from ..calls import current_call, register_tool
from ..render import fields, json_block, table, tabs_line
from .lookup import path_segment

if TYPE_CHECKING:
    from ..server import Session

#: The longest a draw waits for the user's answer (the draw route's own cap).
DRAW_WAIT_SECONDS = 25.0


def _verdict_text(verdict: dict[str, Any]) -> str:
    """The validate route's verdict as text: pass or each refusal by node, then the prediction."""
    if verdict.get("valid"):
        parts = ["The check passes."]
    else:
        refused = verdict.get("refusals") or [{"message": e} for e in verdict.get("errors") or []]
        lines = [f"- {'node ' + r['nodeId'] + ': ' if r.get('nodeId') else ''}{r['message']}"
                 for r in refused]
        parts = [f"The check refuses this pipeline ({len(lines)} "
                 f"{'reason' if len(lines) == 1 else 'reasons'}):\n" + "\n".join(lines)]
    for label, key in (("Warnings", "warnings"), ("Drafts", "draftNotices")):
        if verdict.get(key):
            parts.append(f"{label}:\n" + "\n".join(f"- {w}" for w in verdict[key]))
    prediction = verdict.get("cachePrediction")
    if prediction is not None:
        if prediction.get("blocked_reason"):
            parts.append(f"No cache prediction: {prediction['blocked_reason']}")
        else:
            parts.append("What a run would do with each step:\n" + table(
                ["node", "sample", "variant", "prediction", "reason", "reuses run"],
                [[r["node_id"], r["sample"], r["variant"], r["status"], r.get("reason"),
                  r.get("source_run_id")] for r in prediction.get("rows") or []]))
    return "\n\n".join(parts)


def register_builder_tools(server: MCPServer, session: Session) -> None:
    """Register ``check``, ``builder``, ``return_lineage``, ``draw`` and ``reopen_lineage``.

    Args:
        server: The server.
        session: What its tools share.
    """
    canvas = session.canvas

    async def check(document: dict[str, Any], predict_cache: bool = False) -> str:
        """Check a pipeline document as a run would take it: the verdict draw and run give.

        Args:
            document: The whole pipeline document (as builder returns it).
            predict_cache: Also say, for a document that passes, which steps
                would reuse a cached result and which would run.
        """
        params = {"predict_cache": "true"} if predict_cache else None
        verdict = (await canvas.request("POST", "/api/workflow/validate", params=params,
                                        json_body=document)).json()
        return _verdict_text(verdict)

    async def builder(tab: str | None = None) -> str:
        """Read the Builder: the pipeline open in the canvas, the selection and the stamp.

        Args:
            tab: The id of the tab to read; the active tab (the one the user
                worked in last) when left out.
        """
        params = {"tab": tab} if tab else None
        body = (await canvas.request("GET", "/api/canvas/builder", params=params)).json()
        last = body.get("lastDraw")
        head = fields([
            ("Tab", f"{body['tabId']} ({body.get('name') or 'unnamed pipeline'}), "
                    f"last active {body.get('lastActive')}"),
            ("Stamp", body.get("stamp") or "none (the Builder is empty)"),
            ("Selected nodes", body.get("selection") or "none"),
            ("Last draw", f"{last['drawId']}: {last.get('outcome') or 'not answered yet'}"
             if last else None),
        ])
        others = body.get("otherTabs") or []
        parts = [tabs_line(body), head]
        if others:
            parts.append("Other open tabs:\n" + table(
                ["tab", "pipeline", "last active"],
                [[t["tabId"], t.get("name"), t.get("lastActive")] for t in others]))
        pipeline = body.get("pipeline")
        parts.append("Pipeline:\n" + (json_block(pipeline) if pipeline else "none (empty)"))
        return "\n\n".join(p for p in parts if p)

    async def return_lineage(run_id: str | None = None, pipeline_id: str | None = None) -> str:
        """The document that made a run (every earlier step) or a pipeline (as drawn).

        Args:
            run_id: A run: its lineage, every earlier step spelled out, also
                those behind run references.
            pipeline_id: A pipeline: the document as it was drawn, run
                references kept.
        """
        if (run_id is None) == (pipeline_id is None):
            raise ToolError(refusals.one_id_of_two("return_lineage"))
        if run_id is not None:
            document = (await canvas.request(
                "GET", f"/api/runs/{path_segment(run_id)}/lineage-pipeline")).json()
            head = f"The lineage of run {run_id}, every earlier step spelled out:"
        else:
            assert pipeline_id is not None  # the check above takes exactly one id
            document = (await canvas.request(
                "GET", f"/api/workflow/{path_segment(pipeline_id)}/editable")).json()
            head = f"Pipeline {pipeline_id}'s document as it was drawn:"
        return f"{head}\n{json_block(document)}"

    async def _draw(body: dict[str, Any]) -> str:
        """Send one draw to the draw route and say what came of it."""
        call = current_call.get()
        limit = call.limit if call is not None else session.calls.limits.long
        # Shorter than the request's own limit, so the route answers "the bar
        # is showing" before the request (and the tool's deadline) runs out.
        body["wait_seconds"] = min(DRAW_WAIT_SECONDS, limit / 2)
        answer = (await canvas.request("POST", "/api/canvas/draw", json_body=body)).json()
        running = (refusals.pipeline_still_running(body["pipeline_id"])
                   if answer.get("running") and body.get("pipeline_id") else "")
        if answer.get("status") != "answered":
            parts = [tabs_line(answer), refusals.draw_showing(answer["tabId"]), running]
        else:
            document = answer.get("document")
            parts = [tabs_line(answer),
                     refusals.draw_answered(answer["outcome"], bool(answer.get("changed"))),
                     running,
                     fields([("Tab", f"{answer['tabId']} "
                                     f"({answer.get('name') or 'unnamed pipeline'})"),
                             ("Stamp", answer.get("stamp") or "none (the Builder is empty)")]),
                     "The Builder's document now:\n"
                     + (json_block(document) if document else "none (empty)")]
        return "\n\n".join(p for p in parts if p)

    async def draw(document: dict[str, Any], stamp: str | None = None,
                   tab: str | None = None) -> str:
        """Replace the Builder's pipeline with a whole document; the user decides whether to load it.

        The document is checked first, as check checks it: a document the
        check refuses never reaches the Builder. The canvas then shows the
        user a bar (Load / Dismiss) unless they chose to load agent drawings
        without asking. The result says what the user chose, with the
        Builder's document as it is now, or that the bar is still showing.

        Args:
            document: The whole pipeline document (builder's, changed).
            stamp: The stamp builder returned with the document you changed;
                needed unless the Builder is empty.
            tab: The id of the tab to draw into; the active tab when left out.
        """
        body: dict[str, Any] = {"document": document, "stamp": stamp}
        if tab:
            body["tab"] = tab
        return await _draw(body)

    async def reopen_lineage(run_id: str | None = None, pipeline_id: str | None = None,
                             stamp: str | None = None, tab: str | None = None) -> str:
        """Open a run's or a pipeline's lineage in the Builder, as History's Open does.

        It is drawn as draw draws a document: checked first, then the user
        decides. A pipeline still running is opened to watch.

        Args:
            run_id: A run: its lineage, every earlier step spelled out.
            pipeline_id: A pipeline: the document as it was drawn.
            stamp: The stamp builder returned; needed unless the Builder is empty.
            tab: The id of the tab to open it in; the active tab when left out.
        """
        # The draw route refuses this too, but its refusal names ``document``,
        # which reopen_lineage does not take: the tool says it in its own words.
        if (run_id is None) == (pipeline_id is None):
            raise ToolError(refusals.one_id_of_two("reopen_lineage"))
        body: dict[str, Any] = {"stamp": stamp}
        body.update({"run_id": run_id} if run_id is not None else {"pipeline_id": pipeline_id})
        if tab:
            body["tab"] = tab
        return await _draw(body)

    register_tool(server, session.calls, check, kind="long")
    register_tool(server, session.calls, builder, kind="read")
    register_tool(server, session.calls, return_lineage, kind="read")
    register_tool(server, session.calls, draw, kind="long", changes=True)
    register_tool(server, session.calls, reopen_lineage, kind="long", changes=True)
