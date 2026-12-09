"""The register tools: ``register_module``, ``register_method``, ``register_sample``, ``register_env``.

Each wraps its canvas route; the canvas's checks and plans are the rule, and
a check that failed comes back listed, with nothing written.
``register_method`` applies only a plan it showed: called without
``token`` it returns the plan and its token, and called again with the
token it registers. ``register_env`` plans the build (the canvas's checks
and a token), then starts it under an id wfc-mcp minted, so a start whose
connection dropped is sent once more without starting twice
(:mod:`wfc.mcp.long_work`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .. import refusals
from ..calls import register_tool
from ..long_work import check_wait, new_env_build_id, send_once_more, wait_for_end
from .lookup import env_build_path, env_build_text

if TYPE_CHECKING:
    from ..server import Session

#: The registration routes.
MODULES_PATH = "/api/registry/modules"
METHODS_PATH = "/api/registry/methods"
SAMPLES_PATH = "/api/registry/samples"
ENV_PLAN_PATH = "/api/registry/envs/plan"
ENV_BUILD_PATH = "/api/registry/envs/build"
#: The query that makes a route plan instead of write.
DRY_RUN = {"dryRun": "true"}


def require_checks(tool: str, answer: dict[str, Any]) -> None:
    """Refuse a registration answer whose pre-checks failed.

    Args:
        tool: The tool that sent the request.
        answer: The route's ``{ok, preChecks: [{status, label, detail}]}``.

    Raises:
        ToolError: Listing each failed check, when the answer is not ok.
    """
    if answer.get("ok", True):
        return
    failed = [(c["label"], c.get("detail")) for c in answer.get("preChecks", [])
              if c.get("status") == "fail"]
    raise ToolError(refusals.checks_failed(tool, failed))


def build_ended(build: dict[str, Any]) -> bool:
    """Whether an env build's state says it has ended."""
    # The route's answer has no field that marks every end: ``ended`` stays
    # empty for an interrupted build (its process died; nothing was written).
    # So the two states the route documents as live (EnvBuildOut.state:
    # ``starting``, ``running``) are read here, and every other state is an end.
    return build.get("state") not in ("starting", "running")


def register_register_tools(server: MCPServer, session: Session) -> None:
    """Register the four register tools.

    Args:
        server: The server.
        session: What its tools share.
    """
    canvas = session.canvas

    async def register_module(name: str, description: str | None = None) -> str:
        """Register a module: the group a method belongs to.

        Args:
            name: The module's name.
            description: What its methods are for.
        """
        answer = (await canvas.request("POST", MODULES_PATH,
                                       json_body={"name": name,
                                                  "description": description})).json()
        require_checks("register_module", answer)
        return refusals.registered("Module", name)

    async def register_method(directory: str, module: str, method_name: str | None = None,
                              script: str | None = None, token: str | None = None) -> str:
        """Register a method folder (its method.yaml and script) under a module.

        Without token it returns the plan (which version it adds, what
        changed) and the token that applies it; nothing is written. Called
        again with that token, it registers the plan.

        Args:
            directory: The method folder, relative to the project or absolute.
            module: The registered module it belongs to.
            method_name: The method's name; the folder's name when omitted.
            script: The folder's main script, when it holds more than one.
            token: The plan's token, from a call without it.
        """
        body = {"directory": directory, "module": module, "method_name": method_name,
                "script": script}
        if token is None:
            answer = (await canvas.request("POST", METHODS_PATH, params=DRY_RUN,
                                           json_body=body, changes=False)).json()
            require_checks("register_method", answer)
            plan = answer["plan"]
            return "\n\n".join([plan["message"],
                                refusals.plan_to_confirm("register_method", plan["token"])])
        answer = (await canvas.request("POST", METHODS_PATH,
                                       json_body={**body, "plan_token": token})).json()
        require_checks("register_method", answer)
        not_copied = answer.get("notCopied") or []
        parts = [answer.get("message") or "", answer.get("advice") or "",
                 f"Not copied: {', '.join(not_copied)}" if not_copied else ""]
        return "\n\n".join(p for p in parts if p)

    async def register_sample(name: str, source: str, registration_mode: str = "copy",
                              description: str | None = None) -> str:
        """Register a sample: a data file or folder pipelines read.

        Args:
            name: The sample's name.
            source: The file or folder, relative to the project or absolute.
            registration_mode: ``copy`` (wfc keeps its own copy) or another
                mode ``wfc register-sample`` takes.
            description: What the sample is.
        """
        await canvas.request("POST", SAMPLES_PATH, json_body={
            "name": name, "source": source, "registration_mode": registration_mode,
            "description": description})
        return refusals.registered("Sample", name)

    async def register_env(name: str, spec: str | None = None, backend: str | None = None,
                           from_path: str | None = None, image: str | None = None,
                           base_image: str | None = None, force: bool = False,
                           interpreter_path: str | None = None,
                           python_path: str | None = None, groups: list[str] | None = None,
                           extras: list[str] | None = None, no_push: bool = False,
                           wait_seconds: float = 0) -> str:
        """Register an environment: build its image as wfc register-env does.

        The canvas checks the request first; a failed check starts nothing.
        The build runs on after this call returns: status with its id
        follows it, cancel stops it.

        Args:
            name: The env's name.
            spec: What to capture, e.g. ``conda:<env>`` or a lock file spec.
            backend: The env's backend, when the spec does not say it.
            from_path: A project folder to build from.
            image: An image to register as it is.
            base_image: The image to build on.
            force: Replace an env already registered under the name.
            interpreter_path: The interpreter to capture.
            python_path: The Python inside the image.
            groups: Dependency groups to install.
            extras: Extras to install.
            no_push: Keep the image local.
            wait_seconds: Wait up to this long (at most 45 s) for the build
                to end, then say how far it got; 0 returns once it started.
        """
        check_wait("register_env", wait_seconds)
        request = {k: v for k, v in {
            "name": name, "spec": spec, "backend": backend, "from_path": from_path,
            "image": image, "base_image": base_image, "force": force,
            "interpreter_path": interpreter_path, "python_path": python_path,
            "groups": groups, "extras": extras, "no_push": no_push}.items() if v is not None}
        plan = (await canvas.request("POST", ENV_PLAN_PATH, json_body=request,
                                     changes=False)).json()
        if not plan["ok"]:
            failed = [(c["name"], c.get("message")) for c in plan["checks"] if not c["ok"]]
            raise ToolError(refusals.checks_failed("register_env", failed,
                                                   plan.get("message")))
        build_id = new_env_build_id()
        build = await send_once_more(canvas, ENV_BUILD_PATH,
                                     {**request, "token": plan["token"],
                                      "build_id": build_id}, build_id)
        started = build["buildId"]
        notice = refusals.env_build_started(started, bool(build.get("existing")))
        parts = [notice]
        if wait_seconds > 0:
            build, ended = await wait_for_end(canvas, env_build_path(started), wait_seconds,
                                              build_ended, id_=started, started=notice)
            if not ended:
                parts.append(refusals.still_running("Env build", started, wait_seconds))
        parts.append(env_build_text(build))
        return "\n\n".join(parts)

    register_tool(server, session.calls, register_module, kind="long", changes=True)
    register_tool(server, session.calls, register_method, kind="long", changes=True)
    register_tool(server, session.calls, register_sample, kind="long", changes=True)
    register_tool(server, session.calls, register_env, kind="long", changes=True)
