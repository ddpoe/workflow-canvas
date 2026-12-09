"""The look-up tools: ``list``, ``method``, ``show_run``, ``view``, ``status`` and ``logs``.

Each parses its arguments, calls the canvas route that answers it (``view``
and the id-routed ``status`` and ``logs`` pick one of two) and renders the
answer as plain text through :mod:`wfc.mcp.render`, or as an image for
``view``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.types import Image

from .. import refusals
from ..calls import register_tool
from ..canvas import refusal_text
from ..long_work import ENV_BUILD_PREFIX
from ..render import cut_footer, fields, json_block, table, with_footer

if TYPE_CHECKING:
    from ..server import Session

#: What ``list`` lists, each with the route that lists it.
LIST_ROUTES: dict[str, str] = {
    "modules": "/api/registry/modules",
    "methods": "/api/registry/methods",
    "samples": "/api/registry/samples",
    "envs": "/api/registry/envs",
    "drafts": "/api/registry/drafts",
    "runs": "/api/wfc/runs",
    "pipelines": "/api/wfc/pipelines",
}

#: How many rows ``list`` shows unless told otherwise.
LIST_DEFAULT_LIMIT = 50
#: The most lines ``logs`` returns unless told otherwise (the route's default).
LOGS_DEFAULT_TAIL = 200
#: The most bytes ``view`` shows of a text, JSON or table file, and of an SVG's source.
VIEW_TEXT_BYTES = 65536
#: The most lines of a pipeline's own log ``status`` shows.
STATUS_LOG_LINES = 20

def is_env_build(id_: str) -> bool:
    """Whether *id_* names an env build rather than a pipeline or a run.

    Any other id ``status``, ``logs`` and ``cancel`` take is a pipeline's
    (``status``, ``cancel``) or a run's (``logs``).

    A routing choice only, not the rule for a valid id: Environments owns
    that rule (``envbuild-<uuid4>``) and wfc-mcp may not import it, so the
    prefix picks the route and the route refuses an id it does not know.
    """
    return id_.startswith(ENV_BUILD_PREFIX)


def path_segment(value: str | int) -> str:
    """One path segment, quoted so a ``/`` in it cannot reach another route."""
    return quote(str(value), safe="")


def pipeline_status_path(pipeline_id: str) -> str:
    """The route that answers a pipeline's status."""
    return f"/api/workflow/status/{path_segment(pipeline_id)}"


def env_build_path(build_id: str) -> str:
    """The route that answers an env build's state."""
    return f"/api/registry/envs/builds/{path_segment(build_id)}"


def pipeline_status_text(body: dict[str, Any]) -> str:
    """A pipeline's status answer as text: its state, each step's runs, its log's last lines.

    Args:
        body: The status route's answer.

    Returns:
        The text ``status`` gives, and ``run`` after a wait.
    """
    head = fields([
        ("Pipeline", body["job_id"]), ("Status", body.get("overall_status")),
        ("Engine", "running" if body.get("thread_alive") else "not running"),
        ("Error", body.get("error")),
    ])
    nodes = body.get("node_states") or {}
    rows = [[node_id, s.get("status"),
             ", ".join(f"{k} {v}" for k, v in (s.get("tally") or {}).items()),
             s.get("run_ids"), s.get("error")] for node_id, s in nodes.items()]
    parts = [head, table(["node", "status", "runs by status", "run ids", "error"], rows)
             if rows else "No steps have run yet."]
    log = (body.get("log") or "").splitlines()
    if log:
        tail = "\n".join(log[-STATUS_LOG_LINES:])
        footer = (cut_footer(f"{len(log) - STATUS_LOG_LINES} earlier lines of the "
                             f"pipeline's log", "logs gives a run's own log")
                  if len(log) > STATUS_LOG_LINES else "")
        parts.append(with_footer(f"The pipeline's log, last lines:\n{tail}", [footer]))
    return "\n\n".join(parts)


def env_build_text(build: dict[str, Any]) -> str:
    """An env build's state as text.

    Args:
        build: An env build route's answer (``EnvBuildOut``).

    Returns:
        The text ``status`` gives, and ``register_env`` and ``cancel`` after it.
    """
    return fields([
        ("Env build", build["buildId"]), ("Env", build.get("name")),
        ("State", build.get("state")), ("Step", build.get("step")),
        ("Started", build.get("started")), ("Ended", build.get("ended")),
        ("Image", build.get("container")), ("Message", build.get("message")),
        ("Warnings", build.get("warnings")), ("Log", build.get("log")),
    ])


def _when(ms: float | None) -> str | None:
    """A run's start, given in Unix milliseconds, as ISO 8601 UTC to the second."""
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="seconds")


def _registry_rows(what: str, body: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    """A registry list's columns and rows, in the route's order."""
    if what == "modules":
        return (["module", "methods", "description"],
                [[m["name"], m.get("methods"), m.get("description")] for m in body["modules"]])
    if what == "methods":
        return (["method", "env", "versions", "newest", "runs"],
                [[f"{m['module']}.{m['name']}", m.get("env"), len(m.get("versions") or []),
                  next((f"v{v['label']}" for v in m.get("versions") or [] if v.get("newest")),
                       None), m.get("runCount")] for m in body["methods"]])
    if what == "samples":
        return (["sample", "type", "size", "registered", "runs"],
                [[s["name"], s.get("file_type"), s.get("size"), s.get("registered_at"),
                  s.get("runCount")] for s in body["samples"]])
    if what == "envs":
        return (["env", "backend", "methods", "runs", "last run"],
                [[e["spec"], e.get("backend"), e.get("methods"), e.get("run_count"),
                  e.get("last_run_at")] for e in body["envs"]])
    return (["draft", "kind", "folder", "valid", "registers as"],
            [[f"{d['module']}.{d['method']}", d.get("kind"), d.get("folder"), d.get("valid"),
              f"v{d['registersAs']}"] for d in body["drafts"]])


def _history_rows(what: str, rows: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    """The runs' or pipelines' columns and rows, in the order given."""
    if what == "runs":
        return (["run", "method", "sample", "status", "pipeline", "node", "started"],
                [[r["id"], f"{r['module']}.{r['method']}", r.get("dataSource"), r.get("status"),
                  r.get("pipelineId"), r.get("nodeId"), _when(r.get("timestamp"))]
                 for r in rows])
    return (["pipeline", "name", "status", "started", "steps"],
            [[p["pipelineId"], p.get("name"), p.get("status"), p.get("startedAt"),
              f"{p.get('done', 0)}/{p['expected'] if p.get('expected') is not None else '?'}"]
             for p in rows])


def _preview_text(preview: dict[str, Any]) -> str:
    """A preview route's answer as text: a table's rows, or the text, with its cut footer."""
    if preview["kind"] == "table":
        shown = preview["table"]
        rows = shown["rows"]
        columns = shown.get("columns") or [f"column {i + 1}" for i in
                                           range(max((len(r) for r in rows), default=0))]
        rows = [list(r) + [None] * (len(columns) - len(r)) for r in rows]
        body = table(columns, [r[:len(columns)] for r in rows])
    else:
        body = preview.get("text") or ""
    footer = ""
    if preview.get("truncated") or preview.get("reason"):
        footer = cut_footer(preview.get("reason") or "the rest of the file",
                            "export with with_outputs puts the whole file in a run bundle")
    return with_footer(body, [footer])


def register_lookup_tools(server: MCPServer, session: Session) -> None:
    """Register ``list``, ``method``, ``show_run``, ``view``, ``status`` and ``logs``.

    Args:
        server: The server.
        session: What its tools share.
    """
    canvas = session.canvas

    async def list(  # noqa: A001 - the tool's name is the CLI's word
        what: Literal["modules", "methods", "samples", "envs", "drafts", "runs", "pipelines"],
        status: str | None = None, pipeline: str | None = None, method: str | None = None,
        sample: str | None = None, limit: int = LIST_DEFAULT_LIMIT,
    ) -> str:
        """List modules, methods, samples, envs, drafts, runs or pipelines.

        Runs and pipelines come newest first; the others in the registry's order.

        Args:
            what: What to list.
            status: Runs or pipelines with this status only (a run's: success,
                failed, running, cancelled; a pipeline's: running, succeeded,
                failed, cancelled, mixed).
            pipeline: Runs or pipelines of this pipeline id only.
            method: Runs or pipelines of this method only, as module.method.
            sample: Runs or pipelines on this sample only.
            limit: The most rows shown (default 50).
        """
        given = [name for name, value in (("status", status), ("pipeline", pipeline),
                                          ("method", method), ("sample", sample))
                 if value is not None]
        if limit < 1:
            raise ToolError(refusals.limit_below_one(limit, LIST_DEFAULT_LIMIT))
        if what not in ("runs", "pipelines"):
            if given:
                raise ToolError(refusals.filters_not_for(what, given))
            body = (await canvas.request("GET", LIST_ROUTES[what])).json()
            columns, rows = _registry_rows(what, body)
            left = len(rows) - limit
            footer = cut_footer(f"{left} more {what}", "raise limit") if left > 0 else ""
            text = table(columns, rows[:max(limit, 0)]) if rows else f"No {what}."
            return with_footer(text, [footer])
        params: dict[str, Any] = {"limit": limit + 1}
        params.update({name: value for name, value in (("status", status),
                       ("pipeline", pipeline), ("method", method), ("sample", sample))
                       if value is not None})
        found = (await canvas.request("GET", LIST_ROUTES[what], params=params)).json()
        # The route keeps the newest rows in its own order, oldest first.
        newest = found[::-1]
        footer = (cut_footer(f"more {what} match", "raise limit, or narrow with the filters")
                  if len(newest) > limit else "")
        if not newest:
            return f"No {what} match." if given else f"No {what}."
        return with_footer(table(*_history_rows(what, newest[:limit])), [footer])

    async def method(module: str, method: str, version: str | None = None) -> str:
        """A method's contract: its inputs, outputs, parameters, env and files.

        Args:
            module: The method's module.
            method: The method's name.
            version: A version's identity (what a node's pin holds); the
                newest version when left out.
        """
        params = {"version": version} if version else None
        body = (await canvas.request(
            "GET", f"/api/registry/methods/{path_segment(module)}/{path_segment(method)}/detail",
            params=params)).json()
        ver, contract = body.get("version") or {}, body["contract"]
        head = fields([
            ("Method", f"{module}.{method}"),
            ("Version", f"v{ver.get('label')} ({ver.get('identity')})"
             + (", the newest" if ver.get("newest") else "")),
            ("Env", body.get("env")),
            ("Executor", contract.get("executor")),
            ("Runs of this version", ver.get("runCount")),
            ("Files", [f["name"] for f in body.get("files") or []]),
        ])
        return "\n\n".join([head,
                            f"Inputs:\n{json_block(contract.get('input_slots') or {})}",
                            f"Outputs:\n{json_block(contract.get('output_slots') or {})}",
                            f"Parameters:\n{json_block(contract.get('params_schema') or {})}"])

    async def show_run(run_id: str) -> str:
        """One run: its status, method, sample, parameters, metrics and outputs.

        Args:
            run_id: The run's id (list with what='runs' finds it).
        """
        run = (await canvas.request("GET", f"/api/wfc/run/{path_segment(run_id)}")).json()
        head = fields([
            ("Run", run["id"]),
            ("Method", f"{run['module']}.{run['method']}"
             + (f" v{run['version']}" if run.get("version") is not None else "")),
            ("Status", run.get("status")),
            ("Sample", run.get("dataSource")),
            ("Bundled samples", run.get("bundledSamples")),
            ("Pipeline", run.get("pipelineId")),
            ("Pipeline name", run.get("pipelineName")),
            ("Node", run.get("nodeId")),
            ("Started", _when(run.get("timestamp"))),
            ("Duration (s)", run.get("duration")),
            ("Reused the results of run", run.get("cacheSourceRunId")),
            ("Upstream runs", run.get("upstreamRunIds")),
            ("Error", run.get("error_message")),
            ("Cancelled because", run.get("cancelReason")),
            ("Tags", run.get("tags")),
        ])
        outputs = run.get("outputs") or {}
        parts = [head,
                 f"Parameters:\n{json_block(run.get('inputs') or {})}",
                 f"Metrics:\n{json_block(run.get('metrics') or {})}",
                 "Outputs:\n" + (table(["output", "value"], sorted(outputs.items()))
                                 if outputs else "none")]
        if outputs:
            parts.append("view shows an output: give it the run id and the output's file, "
                         "e.g. <output>/<file> for a folder output.")
        return "\n\n".join(parts)

    async def view(run_id: str, path: str) -> Image | str:
        """Show one output of a run: an image as the image itself, a table or text as its start.

        Args:
            run_id: The run's id.
            path: The output's name as show_run lists it; a file in a folder
                output is <output>/<file>.
        """
        where = f"/api/wfc/run/{path_segment(run_id)}"
        member = quote(path.lstrip("/"), safe="/")
        image_path = f"{where}/image/{member}"
        image = await canvas.request("GET", image_path, params={"size": "view"}, allow=(415,))
        if image.status_code != 415:
            if image.headers.get("content-type", "").startswith("image/svg"):
                return _svg_text(image.content)
            return Image(data=image.content, format="png")
        preview_path = f"{where}/preview/{member}"
        preview = await canvas.request("GET", preview_path,
                                       params={"maxBytes": VIEW_TEXT_BYTES}, allow=(415,))
        if preview.status_code == 415:
            raise ToolError(refusals.not_viewable(
                path, refusal_text("GET", image_path, image),
                refusal_text("GET", preview_path, preview)))
        return _preview_text(preview.json())

    async def status(id: str) -> str:  # noqa: A002 - a pipeline's or an env build's id
        """Whether a pipeline or an env build is still running, and how far it got.

        Args:
            id: A pipeline id (run returns it) or an env build id (envbuild-...).
        """
        if is_env_build(id):
            build = (await canvas.request("GET", env_build_path(id))).json()
            return env_build_text(build)
        body = (await canvas.request("GET", pipeline_status_path(id))).json()
        return pipeline_status_text(body)

    async def logs(id: str, tail: int = LOGS_DEFAULT_TAIL) -> str:  # noqa: A002
        """The last lines of a run's stderr and stdout, or of an env build's log.

        Args:
            id: A run id, or an env build id (envbuild-...).
            tail: How many of the last lines to return (default 200).
        """
        path = (f"{env_build_path(id)}/logs" if is_env_build(id)
                else f"/api/wfc/run/{path_segment(id)}/logs")
        body = (await canvas.request("GET", path, params={"tail": tail})).json()
        parts = [fields([("Status", body.get("status")), ("Error", body.get("error_message"))])]
        for stream in ("stderr", "stdout"):
            lines = body.get(stream) or []
            if lines or not is_env_build(id):
                parts.append(f"{stream}:\n" + ("\n".join(lines) if lines else "(empty)"))
        footer = (cut_footer("earlier lines", f"raise tail (now {tail})")
                  if body.get("truncated") else "")
        return with_footer("\n\n".join(p for p in parts if p), [footer])

    register_tool(server, session.calls, list, kind="read")
    register_tool(server, session.calls, method, kind="read")
    register_tool(server, session.calls, show_run, kind="read")
    register_tool(server, session.calls, view, kind="read")
    register_tool(server, session.calls, status, kind="read")
    register_tool(server, session.calls, logs, kind="read")


def _svg_text(content: bytes) -> str:
    """An SVG as its source, cut to :data:`VIEW_TEXT_BYTES`, saying why it is not an image."""
    text = content[:VIEW_TEXT_BYTES].decode("utf-8", errors="replace")
    footer = (cut_footer(f"{len(content) - VIEW_TEXT_BYTES} more bytes of the SVG",
                         "export with with_outputs puts the whole file in a run bundle")
              if len(content) > VIEW_TEXT_BYTES else "")
    return with_footer("This SVG is shown as its source: an agent cannot be sent an SVG "
                       f"as an image.\n\n{text}", [footer])
