"""The run tools: ``run``, ``cancel``, ``annotate_run`` and ``export``.

``run`` mints the new pipeline's id and sends the document to the canvas's
run route with it, so a start whose connection dropped is sent once more
without starting twice (:mod:`wfc.mcp.long_work`). It returns at once, or
after waiting up to ``wait_seconds`` for the pipeline to end. ``cancel``
stops a pipeline or an env build through the canvas's cancel route for it.
``annotate_run`` sets a run's tags, favourite and archived mark. ``export``
writes only a plan it showed: called without ``token`` it returns the plan
and its token, and called again with the token it writes the bundle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .. import refusals
from ..calls import register_tool
from ..canvas import refusal_body_text
from ..long_work import check_wait, new_pipeline_id, send_once_more, wait_for_end
from ..render import table
from .lookup import (
    env_build_path,
    env_build_text,
    is_env_build,
    path_segment,
    pipeline_status_path,
    pipeline_status_text,
)
from .register import DRY_RUN, build_ended

if TYPE_CHECKING:
    from ..server import Session

EXPORT_PATH = "/api/wfc/export-runs"


def _ended(status: dict[str, Any]) -> bool:
    """Whether a pipeline's status answer says its engine has stopped."""
    return not status.get("thread_alive")


def env_cancel_text(build_id: str, build: dict[str, Any]) -> str:
    """What ``cancel`` says of an env build, from the cancel route's answer.

    Args:
        build_id: The build's id.
        build: The route's answer (``EnvBuildOut`` with ``noop``).

    Returns:
        A headline keyed on the state the route answered: "is cancelled"
        only for ``cancelled``; a build that ended any other way during the
        cancel's wait had ended before the stop took effect; a build still
        live past the route's wait is stopping. Then the build's state, its
        message among it.
    """
    state = build.get("state")
    if build.get("noop"):
        headline = refusals.cancelled("Env build", build_id, True)
    elif state == "cancelled":
        headline = refusals.cancelled("Env build", build_id, False)
    elif build_ended(build):
        headline = refusals.ended_before_stop("Env build", build_id, str(state))
    else:
        headline = refusals.stop_asked("Env build", build_id)
    return "\n\n".join([headline, env_build_text(build)])


def register_run_tools(server: MCPServer, session: Session) -> None:
    """Register ``run`` and ``cancel``.

    Args:
        server: The server.
        session: What its tools share.
    """
    canvas = session.canvas

    async def run(document: dict[str, Any], wait_seconds: float = 0) -> str:
        """Run a pipeline document as the canvas's Run does; returns its pipeline id.

        The document is checked as check checks it; a refused one starts
        nothing. A pipeline runs on after this call returns: status follows
        it, logs reads a run's output.

        Args:
            document: The whole pipeline document (as builder returns it).
            wait_seconds: Wait up to this long (at most 45 s) for the pipeline
                to end, then say how far it got; 0 returns once it started.
        """
        check_wait("run", wait_seconds)
        pipeline_id = new_pipeline_id()
        answer = await send_once_more(canvas, "/api/workflow/run",
                                      {**document, "pipeline_id": pipeline_id}, pipeline_id)
        started = answer["job_id"]
        steps = answer.get("step_map") or {}
        notice = refusals.run_started(started, bool(answer.get("existing")))
        parts = [notice, table(["node", "method"], sorted(steps.items())) if steps else ""]
        if wait_seconds > 0:
            status, ended = await wait_for_end(canvas, pipeline_status_path(started),
                                               wait_seconds, _ended, id_=started,
                                               started=notice)
            if not ended:
                parts.append(refusals.still_running("Pipeline", started, wait_seconds))
            parts.append(pipeline_status_text(status))
        return "\n\n".join(p for p in parts if p)

    async def cancel(id: str) -> str:  # noqa: A002 - a pipeline's or an env build's id
        """Cancel a running pipeline or env build.

        Args:
            id: A pipeline id (run returns it) or an env build id (envbuild-...).
        """
        if is_env_build(id):
            build = (await canvas.request("POST", f"{env_build_path(id)}/cancel")).json()
            return env_cancel_text(id, build)
        answer = (await canvas.request("POST",
                                       f"/api/workflow/cancel/{path_segment(id)}")).json()
        return refusals.cancelled("Pipeline", answer["job_id"], bool(answer.get("noop")))

    async def annotate_run(run_id: str, tags: list[str] | None = None,
                           favorite: bool | None = None, archived: bool | None = None) -> str:
        """Tag a run, mark it a favourite, or archive it; what is not given stays as it is.

        Args:
            run_id: The run (list with what='runs' finds it).
            tags: The run's tags, replacing the ones it has ([] clears them).
            favorite: Mark it a favourite (true) or not (false).
            archived: Archive it (true) or bring it back (false).
        """
        patch = {k: v for k, v in {"tags": tags, "favorite": favorite,
                                   "archived": archived}.items() if v is not None}
        if not patch:
            raise ToolError(refusals.annotate_nothing())
        await canvas.request("PATCH", f"/api/wfc/run/{path_segment(run_id)}", json_body=patch)
        changed = [f"tags {', '.join(tags) if tags else '(none)'}" if tags is not None else "",
                   ("a favourite" if favorite else "not a favourite")
                   if favorite is not None else "",
                   ("archived" if archived else "not archived") if archived is not None else ""]
        return refusals.run_annotated(run_id, [c for c in changed if c])

    async def export(run_ids: list[str], out: str, with_outputs: bool = False,
                     with_image: bool = False, token: str | None = None) -> str:
        """Export runs as a run bundle (a zip another wfc project can import).

        Without token it returns the plan (every step the bundle holds) and
        the token that writes it; nothing is written. Called again with that
        token, it writes the bundle to out.

        Args:
            run_ids: The runs to export; the steps they came from come along.
            out: The zip file to write, relative to the project or absolute;
                a file already there is written over.
            with_outputs: Include the runs' output files.
            with_image: Include each step's env image.
            token: The plan's token, from a call without it.
        """
        # The canvas applies Run bundle's rules to the runs and to out on both
        # calls; the tool only writes the bytes the download sends.
        body = {"run_ids": run_ids, "out": out, "with_outputs": with_outputs,
                "with_image": with_image}
        target = canvas.require_project() / out
        if token is None:
            answer = (await canvas.request("POST", EXPORT_PATH, params=DRY_RUN,
                                           json_body=body, changes=False)).json()
            if answer.get("refusal") is not None:
                # The 409 the download would answer, read as the download's is.
                raise ToolError(refusal_body_text("POST", EXPORT_PATH, 409, answer["refusal"]))
            plan = answer["plan"]
            steps = table(["step", "run", "method", "sample"],
                          [[s["number"], s["run_id"], s["method"], s["sample"]]
                           for s in plan["steps"]])
            return "\n\n".join([steps, *plan.get("warning_lines", []),
                                refusals.plan_to_confirm("export", plan["token"])])
        response = await canvas.request("POST", EXPORT_PATH,
                                        json_body={**body, "plan_token": token})
        replaced = target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.content)
        return refusals.exported(target, len(response.content), replaced)

    register_tool(server, session.calls, run, kind="other", changes=True)
    register_tool(server, session.calls, cancel, kind="other", changes=True)
    register_tool(server, session.calls, annotate_run, kind="other", changes=True)
    register_tool(server, session.calls, export, kind="long", changes=True)
