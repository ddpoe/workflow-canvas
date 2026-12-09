"""The draft tools: ``draft_add``, ``draft_update``, ``draft_check``, ``draft_run``, ``draft_remove``.

Each wraps the Registry's draft route; what a draft is and what removing
one deletes are the canvas's (Registration's and Execution's) rules.
``draft_remove`` deletes only a plan it showed: called without ``token`` it
returns the plan and its token, and called again with the token it deletes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer

from .. import refusals
from ..calls import register_tool
from ..render import fields, table
from .lookup import path_segment
from .register import DRY_RUN

if TYPE_CHECKING:
    from ..server import Session

DRAFTS_PATH = "/api/registry/drafts"


def _draft_path(module: str, method: str) -> str:
    """The route of one draft."""
    return f"{DRAFTS_PATH}/{path_segment(module)}/{path_segment(method)}"


def _check_text(check: dict[str, Any]) -> str:
    """A draft's Registration check as lines, each ``ok`` or ``FAILED``."""
    head = "Registration check: passes." if check.get("ok") else "Registration check: fails."
    lines = [f"{'ok' if line['ok'] else 'FAILED'}  {line['text']}"
             for line in check.get("lines", [])]
    return "\n".join([head, *lines])


def _draft_text(draft: dict[str, Any]) -> str:
    """A draft entry as ``Label: value`` lines."""
    return fields([
        ("Draft", f"{draft['module']}/{draft['method']}"),
        ("Folder", draft.get("folder")),
        ("Registers as", f"v{draft['registersAs']}"),
        ("Valid", "yes" if draft.get("valid", True) else "no: " + "; ".join(
            draft.get("reasons") or []))])


def _draft_run_text(run: dict[str, Any]) -> str:
    """A draft run's detail: its pipeline, status, tally and each node's steps."""
    head = fields([
        ("Draft run of", f"{run['module']}/{run['method']}"),
        ("Pipeline", run.get("pipelineName") or run["pipelineId"]),
        ("Pipeline id", run["pipelineId"]),
        ("Started", run.get("startedAt")),
        ("Status", run.get("status")),
        ("Steps", ", ".join(f"{n} {k}" for k, n in sorted((run.get("tally") or {}).items()))),
        ("Kept until", run.get("keptUntil"))])
    rows = [[node["nodeId"], f"{node['module']}/{node['method']}",
             "draft" if node.get("isDraft") else "", step["sample"], step["status"],
             step["draftString"]]
            for node in run.get("nodes", []) for step in node.get("steps", [])]
    steps = table(["node", "method", "", "sample", "status", "draft run id"], rows)
    return "\n\n".join([head, steps]) if rows else head


def register_draft_tools(server: MCPServer, session: Session) -> None:
    """Register the five draft tools.

    Args:
        server: The server.
        session: What its tools share.
    """
    canvas = session.canvas

    async def draft_add(module: str, folder: str) -> str:
        """Add a method folder as a draft of a module, to run it before registering it.

        Args:
            module: The registered module the draft belongs to.
            folder: The method folder (its method.yaml and script).
        """
        answer = (await canvas.request("POST", DRAFTS_PATH,
                                       json_body={"module": module, "folder": folder})).json()
        draft = answer.get("draft")
        return "\n\n".join([answer["message"], _draft_text(draft) if draft else ""]).strip()

    async def draft_update(module: str, method: str) -> str:
        """Read a draft's method.yaml again (nothing is registered or run).

        Args:
            module: The draft's module.
            method: The draft's method.
        """
        answer = (await canvas.request("POST",
                                       f"{_draft_path(module, method)}/update")).json()
        return "\n\n".join([answer["message"], _draft_text(answer["draft"])])

    async def draft_check(module: str, method: str) -> str:
        """Check a draft as registering it would; nothing is written.

        Args:
            module: The draft's module.
            method: The draft's method.
        """
        check = (await canvas.request("GET", f"{_draft_path(module, method)}/check")).json()
        return _check_text(check)

    async def draft_run(module: str, method: str) -> str:
        """Read a draft's latest draft run: its pipeline, status and each step.

        Args:
            module: The draft's module.
            method: The draft's method.
        """
        run = (await canvas.request("GET", f"{_draft_path(module, method)}/draft-run")).json()
        return _draft_run_text(run)

    async def draft_remove(module: str, method: str, outputs_only: bool = False,
                           token: str | None = None) -> str:
        """Remove a draft (or only its draft run's outputs); the method folder is never touched.

        Without token it returns what would be deleted and the token that
        deletes it; nothing is deleted. Called again with that token, it
        deletes.

        Args:
            module: The draft's module.
            method: The draft's method.
            outputs_only: Delete only the latest draft run, keeping the draft.
            token: The plan's token, from a call without it.
        """
        path = _draft_path(module, method) + ("/draft-run" if outputs_only else "")
        if token is None:
            answer = (await canvas.request("DELETE", path, params=DRY_RUN,
                                           changes=False)).json()
            return "\n\n".join([answer["message"],
                                refusals.plan_to_confirm("draft_remove",
                                                         answer["plan"]["token"])])
        answer = (await canvas.request("DELETE", path, params={"planned": token})).json()
        return answer["message"]

    for tool in (draft_add, draft_update, draft_check, draft_run, draft_remove):
        register_tool(server, session.calls, tool, kind="long",
                      changes=tool not in (draft_check, draft_run))
